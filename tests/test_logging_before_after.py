"""Before/after log comparison harness for the logging overhaul (LOG-43, Seam 7).

This module executes the same seven synthetic scenarios twice: once against a
representative legacy stdlib logging baseline ("before") and once through the
new ``pda_logging`` runtime and real instrumented components ("after"). It does
not freeze exact log sentences; instead it asserts observable comparison
metrics.

Honesty of the "before" baseline
--------------------------------
Pre-overhaul product logging is not retained in production code (issue #535
Out of Scope), so the "before" side is a representative legacy harness rather
than a separate legacy codebase. Each scenario runner is still executed for
real while a stdlib :class:`logging.StreamHandler` with the legacy format
``%(levelname)s %(name)s %(message)s`` is attached, and the harness emits
unstructured legacy records on real logger names (``uvicorn.error`` keepalive
and WebSocket frames, ``aiosqlite`` info lines, module loggers) with legacy
``logger.exception`` formatting. No ``pda_logging`` runtime or redaction is
active during the "before" execution. The "after" side uses the real
``pda_logging`` runtime and real components, so comparisons assert real
observable properties: structured ``EventEnvelope`` fields, a single shared
``trace_id``, noise suppression and zero sensitive leakage.

Scenarios
---------
1. ``normal_chat_turn`` — ``chat.turn.*``, ``llm.request.*`` and
   ``reply.parse.finished`` for one completed turn.
2. ``tool_denial`` — real ``ChatToolSession`` execution: an immutable write
   denial plus an allowed read call, carrying the synthetic argument, result
   and error secrets, emitting ``tool.call.proposed``, ``tool.call.denied`` and
   one ``tool.call.summary`` per call.
3. ``tool_timeout_unknown`` — real ``ChatToolSession`` execution with
   ``tool.call.finished`` ``outcome=timeout`` and ``outcome=unknown`` (with
   ``unknown_reason``) and no automatic retry; argument, result and external
   error secrets enter the execution path.
4. ``jsonc_parts_error`` — ``reply.parse.finished`` with ``parts_error=True``
   and ``recovery_path="parts_error_text_fallback"``.
5. ``widget_render_failure`` — ``widget.render.failed`` with granular
   ``stage``/``reason`` values instead of the opaque ``render_failed`` code.
6. ``streaming_cancellation`` — ``stream.session.started`` plus a single
   ``emit_once`` ``stream.session.cancelled`` with no duplicate close.
7. ``ephemeral_conversation`` — ``ephemeral.session.*`` with zero
   ``trace_id`` and zero content persistence even with every content toggle on.

Before baseline
---------------
The pre-overhaul production logging code is not retained in the repository
after the logging overhaul, so the "before" side is an explicitly synthetic,
representative legacy stdlib harness rather than a replay of removed
production code. Each scenario's raw records are actually emitted through a
plain ``logging.StreamHandler`` with formatter
``"%(levelname)s %(name)s %(message)s"`` on ordinary stdlib loggers, with no
``pda_logging`` runtime, envelope, trace context, redaction, filtering or
``emit_once`` deduplication. Its output demonstrates the raw exposure of that
legacy style; the assertions that carry the contract are the observable
properties of the executed "after" runtime (structured envelopes, shared trace
IDs, terminal deduplication, noise suppression and zero sensitive leakage).
The legacy payload strings are synthetic harness fixtures, not recovered
production log lines.

Comparison metrics
------------------
* **Reconstructability**: every non-ephemeral "after" event carries
  ``schema_version=1``, a shared ``trace_id`` from the active
  ``TraceCarrier`` (every event has a trace mapping), monotonic non-negative
  ``duration_ms`` where measured, and explicit ``outcome``/``reason`` fields.
  The legacy "before" output is unstructured and has no ``EventEnvelope``.
* **Noise reduction**: keepalive frames, readiness probes and no-op state
  updates are emitted through real stdlib loggers in the legacy output and
  suppressed at ``info`` by the new runtime. Terminal events are emitted once
  via ``emit_once`` even when the terminal method is called repeatedly.
* **Zero sensitive leakage**: synthetic user/assistant text, secrets,
  absolute paths, raw URLs/queries, headers, template source, stream frames,
  ephemeral content and ``result_sha256`` digests are absent from every
  "after" operational log (console and JSON Lines), while the legacy output
  exposes them.

Limits
------
The harness is deterministic and self-contained. It uses only in-memory test
doubles and synthetic fixtures; it never calls an external provider, AI model,
network endpoint, database or Redis, and it uses no real machine paths or
credentials. Because no server, database or Redis service is started, the
Seam 7 ``pglite``/``fakeredis``/random-port guidance is not exercised here;
the scenarios have no external dependency to isolate. ARM64, live devices,
real speech playback and real provider behaviour remain unverified by this
test.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue

from pda_agent_runtime.main_agent import (
    CHAT_ATTEMPT_STARTED_EVENT,
    CHAT_DELTA_EVENT,
    CHAT_TURN_CANCELLED_EVENT,
    CHAT_TURN_COMPLETED_EVENT,
    CHAT_TURN_FAILED_EVENT,
    CHAT_TURN_QUEUED_EVENT,
    CHAT_TURN_STARTED_EVENT,
    CHAT_VOICE_EVENT,
    ChatTurnLifecycle,
)
from pda_agent_runtime.provider_router import (
    LLM_REQUEST_FINISHED,
    LLM_REQUEST_FIRST_TOKEN,
    LLM_REQUEST_STARTED,
)
from pda_agent_runtime.reply_format import ReplyRecoveryPath, ReplyStreamParser
from pda_agent_runtime.tool_outcomes import (
    TOOL_CALL_CLAIMED_EVENT,
    TOOL_CALL_DENIED_EVENT,
    TOOL_CALL_FINISHED_EVENT,
    TOOL_CALL_PROPOSED_EVENT,
    TOOL_CALL_SUMMARY_EVENT,
    ToolOutcome,
    tool_outcome_allows_automatic_retry,
)
from pda_api.logging_middleware import RequestLoggingMiddleware
from pda_api.realtime import (
    STREAM_SESSION_CANCELLED,
    STREAM_SESSION_FAILED,
    STREAM_SESSION_FINISHED,
    STREAM_SESSION_STARTED,
    StreamSessionTracker,
)
from pda_logging import (
    ENVELOPE_FIELD_ORDER,
    SCHEMA_VERSION,
    EventEnvelope,
    LoggingRuntimeConfig,
    configure_logging,
    emit,
    shutdown_logging,
)
from pda_logging.content import (
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentCategory,
)
from pda_logging.context import clear_trace
from pda_logging.testing import (
    FakeMonotonicClock,
    MemoryCaptureSink,
    isolated_trace_context,
    make_trace,
)
from pda_mcp.widgets import WidgetEngine, WidgetRenderError, WidgetRequest
from pda_persistence.chat import ActiveSnapshot
from pda_persistence.ephemeral import (
    EPHEMERAL_CLEANUP_FINISHED,
    EPHEMERAL_SESSION_ENTERED,
    EPHEMERAL_SESSION_EXITED,
    EphemeralConversationStore,
)
from pda_persistence.personality import emit_personality_state_changed
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import LLMToolCall
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
    Trace,
)
from pda_worker.chat_tools import (
    ChatToolEntry,
    ChatToolSession,
    build_chat_tool_session,
    tool_alias,
)

_SAFE_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LEGACY_FORMAT = "%(levelname)s %(name)s %(message)s"

_USER_TEXT = "SYNTHETIC_USER_TEXT_535_ALPHA"
_ASSISTANT_TEXT = "SYNTHETIC_ASSISTANT_TEXT_535_BETA"
_SECRET_VALUE = "SYNTHETIC_SECRET_535_GAMMA"
_ABS_PATH = "/home/synthetic-owner/private/synthetic-secret-535.txt"
_RAW_URL = "https://provider.example.test/v1/chat?token=SYNTHETIC_QUERY_535"
_HEADER_VALUE = "Authorization: Bearer SYNTHETIC_HEADER_535"
_RESULT_SHA256 = "0123456789abcdef" * 4
_TEMPLATE_SOURCE = "SYNTHETIC_TEMPLATE_SOURCE_535 {{ state }}"
_WIDGET_DATA = "SYNTHETIC_WIDGET_DATA_535"
_TOOL_ARG_SECRET = "SYNTHETIC_TOOL_ARGUMENT_535"
_TOOL_RESULT_SECRET = "SYNTHETIC_TOOL_RESULT_535"
_TOOL_ERROR_SECRET = "SYNTHETIC_EXTERNAL_TOOL_ERROR_535"
_REPLY_RAW_TEXT = "SYNTHETIC_BROKEN_PART_TEXT_535"
_STREAM_FRAME = "SYNTHETIC_STREAM_FRAME_535"
_EPHEMERAL_CONTENT = "SYNTHETIC_EPHEMERAL_CONTENT_535"
_EPHEMERAL_REPLY = "SYNTHETIC_EPHEMERAL_REPLY_535"
_EPHEMERAL_PERSONA = "SYNTHETIC_EPHEMERAL_PERSONA_535"
_EPHEMERAL_SYSTEM_PROMPT = "SYNTHETIC_EPHEMERAL_SYSTEM_PROMPT_535"
_EPHEMERAL_PERSONALITY = "SYNTHETIC_EPHEMERAL_PERSONALITY_535"
_EPHEMERAL_EMOTION = "SYNTHETIC_EPHEMERAL_EMOTION_535"
_EPHEMERAL_ATTACHMENT_ID = "attachment-secret-535"
_EPHEMERAL_TRACE_ID = "trace-secret-535-ephemeral"
_EPHEMERAL_SPAN_ID = "span-secret-535"
_EPHEMERAL_TURN_ID = "turn-secret-535"
_EPHEMERAL_JOB_ID = "job-secret-535"
_EPHEMERAL_REQUEST_ID = "request-secret-535"
_EPHEMERAL_TOOL_CALL_ID = "tool-secret-535"

_KEEPALIVE_PROBE = '> TEXT \'{"type":"keepalive"}\' [22 bytes]'
_WS_PING_PROBE = "> PING '' [0 bytes]"

_LEGACY_LOGGER_NAMES: tuple[str, ...] = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "aiosqlite",
    "pda_emotion",
    "pda_agent_runtime.main_agent",
    "pda_agent_runtime.provider_router",
    "pda_agent_runtime.reply_format",
    "pda_worker.chat_tools",
    "pda_api.realtime",
    "pda_mcp.widgets",
    "pda_persistence.ephemeral",
)

_TRACE_IDS: dict[str, str] = {
    "normal_chat_turn": "trace-535-chat",
    "tool_denial": "00000000-0000-4000-8000-000000000535",
    "tool_timeout_unknown": "00000000-0000-4000-8000-000000000536",
    "jsonc_parts_error": "trace-535-reply",
    "widget_render_failure": "trace-535-widget",
    "streaming_cancellation": "trace-535-stream",
}


class _RecordingContentSink:
    """In-memory content sink kept separate from operational logs."""

    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        self.records.append(dict(record))


class _FrozenClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class _ProbeArguments(ToolArguments):
    value: str = ""
    note: str = ""
    error: str = ""


def _principal(owner: UUID) -> Principal:
    return Principal(
        owner_id=owner,
        session_id=None,
        mode="enforce",
        authenticated=True,
        role="owner",
        source="agent",
    )


@contextmanager
def _legacy_stdlib_capture() -> Generator[io.StringIO]:
    """Attach a legacy stdlib handler and capture real logger output."""

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(_LEGACY_FORMAT))
    root = logging.getLogger()
    saved_root_handlers = list(root.handlers)
    saved_root_level = root.level
    saved_loggers: dict[
        str, tuple[list[logging.Handler], bool, int, list[Any]]
    ] = {}
    for name in _LEGACY_LOGGER_NAMES:
        target = logging.getLogger(name)
        saved_loggers[name] = (
            list(target.handlers),
            target.propagate,
            target.level,
            list(target.filters),
        )
        target.handlers = []
        target.filters = []
        target.propagate = True
        target.setLevel(logging.INFO)
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    try:
        yield stream
    finally:
        root.handlers = saved_root_handlers
        root.setLevel(saved_root_level)
        for name, (handlers, propagate, level, filters) in saved_loggers.items():
            target = logging.getLogger(name)
            target.handlers = handlers
            target.propagate = propagate
            target.setLevel(level)
            target.filters = filters
        handler.close()


def _emit_legacy_noise() -> None:
    """Emit the pre-overhaul noise that the new runtime suppresses at info."""

    logging.getLogger("uvicorn.error").info(_KEEPALIVE_PROBE)
    logging.getLogger("uvicorn.error").info(_WS_PING_PROBE)
    logging.getLogger("aiosqlite").info("aiosqlite readiness poll")
    logging.getLogger("uvicorn.access").info(
        "GET /health/ready?probe=synthetic HTTP/1.1 200"
    )
    logging.getLogger("pda_emotion").info(
        "no-op state update applied changed=0"
    )


def _parse_envelope_line(line: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(line)
    except ValueError:
        return None
    if (
        isinstance(payload, dict)
        and payload.get("schema_version") == SCHEMA_VERSION
        and "event" in payload
        and "component" in payload
    ):
        return payload
    return None


def _llm_fields(
    *,
    duration_ms: int,
    ttft_ms: int | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    sensitive_probe: bool = False,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "provider_key": "synthetic-provider",
        "model": "synthetic-model",
        "attempt": 1,
        "retry_index": 0,
        "request_kind": "chat",
        "fallback_used": False,
        "duration_ms": duration_ms,
        "ttft_ms": ttft_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": 0,
    }
    if sensitive_probe:
        fields.update(
            {
                "secret": _SECRET_VALUE,
                "raw_url": _RAW_URL,
                "headers": _HEADER_VALUE,
                "result_sha256": _RESULT_SHA256,
                "path": _ABS_PATH,
            }
        )
    return fields


def _emit_noise_probes() -> None:
    """Emit real keepalive/readiness/no-op noise paths at the active level."""

    logging.getLogger("uvicorn.error").info(_KEEPALIVE_PROBE)
    logging.getLogger("uvicorn.error").debug(_WS_PING_PROBE)
    logging.getLogger("aiosqlite").info("aiosqlite readiness poll")
    emit_personality_state_changed({}, {}, trigger="user_edit", state_version=1)

    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    async def ready() -> dict[str, str]:
        return {"status": "ok"}

    app.add_api_route("/health/ready", ready, methods=["GET"])
    with TestClient(app) as client:
        assert client.get("/health/ready").status_code == 200


def _scenario_normal_chat_turn(*, logging_active: bool = True) -> dict[str, Any]:
    clock = FakeMonotonicClock(1000.0)
    trace_id = _TRACE_IDS["normal_chat_turn"]
    with isolated_trace_context(
        make_trace(
            trace_id=trace_id,
            span_id="span-535-chat",
            turn_id="turn-535",
            request_id="request-535",
            job_id="job-535",
        )
    ):
        lifecycle = ChatTurnLifecycle(turn_id="turn-535", clock=clock)
        lifecycle.mark_queued()
        clock.advance_ms(10)
        lifecycle.mark_started()
        with lifecycle.attempt_span(attempt=0, retry_index=0):
            clock.advance_ms(40)
            lifecycle.record_first_token()
            lifecycle.record_delta("chat", _USER_TEXT)
            clock.advance_ms(20)
            lifecycle.record_delta("voice", _ASSISTANT_TEXT)
            emit(
                "provider",
                LLM_REQUEST_STARTED,
                level="info",
                outcome="ok",
                duration_ms=0,
                fields=_llm_fields(duration_ms=0, sensitive_probe=True),
            )
            clock.advance_ms(25)
            emit(
                "provider",
                LLM_REQUEST_FIRST_TOKEN,
                level="info",
                outcome="ok",
                duration_ms=25,
                fields=_llm_fields(duration_ms=25, ttft_ms=25),
            )
            clock.advance_ms(25)
            emit(
                "provider",
                LLM_REQUEST_FINISHED,
                level="info",
                outcome="ok",
                duration_ms=50,
                terminal=True,
                fields=_llm_fields(
                    duration_ms=50,
                    ttft_ms=25,
                    input_tokens=10,
                    output_tokens=20,
                ),
            )
        with lifecycle.persist_span():
            clock.advance_ms(5)
        first_finish = lifecycle.finish(outcome="ok")
        second_finish = lifecycle.finish(
            outcome="failed", reason="llm_failed"
        )
        if logging_active:
            assert first_finish is True
        else:
            # Without an active pda_logging runtime, emit_once is a no-op.
            assert first_finish is False
        assert second_finish is False

        payload = json.dumps(
            {
                "version": 1,
                "chat": _ASSISTANT_TEXT,
                "voice": _ASSISTANT_TEXT,
                "parts": [{"type": "text", "text": _USER_TEXT}],
            },
            ensure_ascii=False,
        )
        parser = ReplyStreamParser()
        for index in range(0, len(payload), 17):
            parser.feed(payload[index : index + 17])
        finish = parser.finish()
        assert finish.content.chat == _ASSISTANT_TEXT
        assert finish.content.voice == _ASSISTANT_TEXT
        assert finish.diagnostics.recovery_path == ReplyRecoveryPath.JSON_OK
        return {"reply_recovery_path": finish.diagnostics.recovery_path.value}


def _scenario_tool_denial() -> dict[str, Any]:
    trace_id = _TRACE_IDS["tool_denial"]
    correlation_id = UUID(trace_id)
    job_id = uuid4()
    request_id = uuid4()
    deny_call_id = "call-deny-535"
    result_call_id = "call-result-535"
    executed: list[str] = []

    async def exercise() -> None:
        owner = uuid4()

        async def invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del trace
            assert isinstance(arguments, _ProbeArguments)
            executed.append(arguments.value)
            return {
                "note": _TOOL_RESULT_SECRET,
                "value": _TOOL_ARG_SECRET,
                "error": _TOOL_ERROR_SECRET,
            }

        immutable = RegisteredTool(
            ToolDefinition(
                tool_id="server.write",
                effect=Effect.SERVER_WRITE,
                argument_type=_ProbeArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"server"}),
            ),
            invoke,
        )
        allowed = RegisteredTool(
            ToolDefinition(
                tool_id="fixture",
                effect=Effect.TASK_READ,
                argument_type=_ProbeArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            invoke,
        )
        service = ToolService(
            MemoryToolStore(),
            ToolRegistry([immutable, allowed]),
        )
        deny_alias = tool_alias("server.write")
        fixture_alias = tool_alias("fixture")
        entries = {
            deny_alias: ChatToolEntry(
                alias=deny_alias,
                tool_id="server.write",
                resource_id="server",
                audit_namespace="tool",
                effect=str(Effect.SERVER_WRITE),
                result_allowlist=frozenset(),
            ),
            fixture_alias: ChatToolEntry(
                alias=fixture_alias,
                tool_id="fixture",
                resource_id="tasks",
                audit_namespace="tool",
                effect=str(Effect.TASK_READ),
                result_allowlist=frozenset({"note"}),
            ),
        }
        session = ChatToolSession(
            service=service,
            principal=_principal(owner),
            correlation_id=correlation_id,
            job_id=job_id,
            entries=entries,
            definitions=(),
            result_allowlists={"fixture": frozenset({"note"})},
        )
        arguments = json.dumps(
            {
                "value": _TOOL_ARG_SECRET,
                "note": _TOOL_RESULT_SECRET,
                "error": _TOOL_ERROR_SECRET,
            },
            ensure_ascii=False,
        )
        with isolated_trace_context(
            make_trace(
                trace_id=trace_id,
                span_id="span-535-tool-deny",
                turn_id="turn-535",
                request_id=str(request_id),
                job_id=str(job_id),
                tool_call_id=deny_call_id,
            )
        ):
            denied_content = await session.execute(
                LLMToolCall(
                    id=deny_call_id,
                    name=deny_alias,
                    arguments=arguments,
                ),
                request_id=request_id,
            )
            result_content = await session.execute(
                LLMToolCall(
                    id=result_call_id,
                    name=fixture_alias,
                    arguments=arguments,
                ),
                request_id=request_id,
            )
        assert '"code":"immutable_deny"' in denied_content
        assert '"status":"succeeded"' in result_content
        assert _TOOL_RESULT_SECRET in result_content

    asyncio.run(exercise())
    return {
        "tool_call_ids": (deny_call_id, result_call_id),
        "executed_count": len(executed),
    }


def _scenario_tool_timeout_unknown() -> dict[str, Any]:
    trace_id = _TRACE_IDS["tool_timeout_unknown"]
    correlation_id = UUID(trace_id)
    job_id = uuid4()
    request_id = uuid4()
    timeout_call_id = "call-timeout-535"
    unknown_call_id = "call-unknown-535"
    calls: list[str] = []

    async def exercise() -> None:
        owner = uuid4()

        async def timeout_invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            calls.append("timeout")
            await asyncio.sleep(0.05)
            return {"late": _TOOL_RESULT_SECRET}

        async def unknown_invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            calls.append("unknown")
            raise OSError(_TOOL_ERROR_SECRET)

        timeout_tool = RegisteredTool(
            ToolDefinition(
                tool_id="fixture.timeout",
                effect=Effect.TASK_READ,
                argument_type=_ProbeArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            timeout_invoke,
        )
        unknown_tool = RegisteredTool(
            ToolDefinition(
                tool_id="fixture.error",
                effect=Effect.TASK_READ,
                argument_type=_ProbeArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            unknown_invoke,
        )
        service = ToolService(
            MemoryToolStore(),
            ToolRegistry([timeout_tool, unknown_tool]),
            timeout=0.01,
        )
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=correlation_id,
            job_id=job_id,
        )
        assert session is not None
        arguments = json.dumps(
            {
                "value": _TOOL_ARG_SECRET,
                "note": _TOOL_RESULT_SECRET,
                "error": _TOOL_ERROR_SECRET,
            },
            ensure_ascii=False,
        )
        with isolated_trace_context(
            make_trace(
                trace_id=trace_id,
                span_id="span-535-tool-outcome",
                turn_id="turn-535",
                request_id=str(request_id),
                job_id=str(job_id),
            )
        ):
            timeout_content = await session.execute(
                LLMToolCall(
                    id=timeout_call_id,
                    name=tool_alias("fixture.timeout"),
                    arguments=arguments,
                ),
                request_id=request_id,
            )
            unknown_content = await session.execute(
                LLMToolCall(
                    id=unknown_call_id,
                    name=tool_alias("fixture.error"),
                    arguments=arguments,
                ),
                request_id=request_id,
            )
        assert '"code":"tool_timeout"' in timeout_content
        assert '"code":"tool_adapter_failed"' in unknown_content
        assert calls == ["timeout", "unknown"]

    asyncio.run(exercise())
    assert not tool_outcome_allows_automatic_retry(ToolOutcome.TIMEOUT)
    assert not tool_outcome_allows_automatic_retry(ToolOutcome.UNKNOWN)
    return {"tool_call_ids": (timeout_call_id, unknown_call_id)}


def _scenario_jsonc_parts_error() -> dict[str, Any]:
    trace_id = _TRACE_IDS["jsonc_parts_error"]
    raw = (
        '{"version":1,"parts":[{"type":"text" "text":"'
        + _REPLY_RAW_TEXT
        + '"}]}'
    )
    with isolated_trace_context(
        make_trace(
            trace_id=trace_id,
            span_id="span-535-reply",
            turn_id="turn-535",
            request_id="request-535",
            job_id="job-535",
        )
    ):
        parser = ReplyStreamParser()
        parser.feed(raw)
        finish = parser.finish()
    assert finish.content.chat == raw
    assert finish.diagnostics.parts_error is True
    assert (
        finish.diagnostics.recovery_path
        is ReplyRecoveryPath.PARTS_ERROR_TEXT_FALLBACK
    )
    return {
        "parts_error": finish.diagnostics.parts_error,
        "recovery_path": finish.diagnostics.recovery_path.value,
    }


def _scenario_widget_render_failure() -> dict[str, Any]:
    trace_id = _TRACE_IDS["widget_render_failure"]

    async def exercise() -> None:
        with isolated_trace_context(
            make_trace(
                trace_id=trace_id,
                span_id="span-535-widget",
                turn_id="turn-535",
                request_id="request-535",
                job_id="job-535",
            )
        ):
            engine = WidgetEngine()
            with pytest.raises(WidgetRenderError):
                await engine.render(
                    uuid4(),
                    WidgetRequest(mode="template", widget_id="missing-widget"),
                )
            with pytest.raises(WidgetRenderError):
                await engine.render(
                    uuid4(),
                    WidgetRequest(
                        mode="generated",
                        template="{% if %}" + _TEMPLATE_SOURCE,
                        data={"value": _WIDGET_DATA},
                    ),
                )

    asyncio.run(exercise())
    return {}


def _scenario_streaming_cancellation(
    *, logging_active: bool = True
) -> dict[str, Any]:
    trace_id = _TRACE_IDS["streaming_cancellation"]
    clock = FakeMonotonicClock(500.0)
    with isolated_trace_context(
        make_trace(
            trace_id=trace_id,
            span_id="span-535-stream",
            turn_id="turn-535",
            request_id="request-535",
            job_id="job-535",
        )
    ):
        tracker = StreamSessionTracker(
            clock=clock, session_id="session-cancel-535"
        )
        started = tracker.started()
        assert started is logging_active
        clock.advance_ms(15)
        assert tracker.record_frame(_STREAM_FRAME) is True
        clock.advance_ms(10)
        cancelled = tracker.cancelled(reason="client_cancelled")
        assert cancelled is logging_active
        assert tracker.cancelled(reason="client_cancelled") is False
        assert tracker.finish() is False
        assert tracker.close() is False
    return {}


def _scenario_ephemeral_conversation() -> dict[str, Any]:
    clock = _FrozenClock(datetime(2026, 12, 31, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(ttl_seconds=60, clock=clock)
    content_sink = _RecordingContentSink()
    config = ContentCaptureConfig(
        chat_logging=True,
        log_user_messages=True,
        log_assistant_responses=True,
        log_tool_io=True,
        tool_io_scope="both",
        log_raw_model_jsonc=True,
        log_stream_frames=True,
        log_network_metadata=True,
    )
    policy = ContentCapturePolicy(config, content_sink)
    owner = uuid4()
    snapshot = ActiveSnapshot(
        persona_id=uuid4(),
        persona_name=_EPHEMERAL_PERSONA,
        system_prompt=_EPHEMERAL_SYSTEM_PROMPT,
        personality_expression=_EPHEMERAL_PERSONALITY,
    )
    trace = make_trace(
        trace_id=_EPHEMERAL_TRACE_ID,
        span_id=_EPHEMERAL_SPAN_ID,
        turn_id=_EPHEMERAL_TURN_ID,
        job_id=_EPHEMERAL_JOB_ID,
        request_id=_EPHEMERAL_REQUEST_ID,
        tool_call_id=_EPHEMERAL_TOOL_CALL_ID,
    )

    async def exercise() -> dict[str, Any]:
        with isolated_trace_context(trace):
            status = await store.start(owner, snapshot)
            assert status.conversation_id is not None
            await store.submit(owner, uuid4(), _EPHEMERAL_CONTENT, uuid4())
            claim = await store.claim(owner, uuid4())
            assert claim is not None
            await store.finish(claim, "chat.completed", reply=_EPHEMERAL_REPLY)
            await store.stop(owner)
            await store.start(owner, snapshot)
            clock.now += timedelta(seconds=61)
            assert await store.cleanup_expired() == 1

            payload = {
                "user_message": _EPHEMERAL_CONTENT,
                "assistant_response": _EPHEMERAL_REPLY,
                "conversation_id": str(status.conversation_id),
                "attachment_id": _EPHEMERAL_ATTACHMENT_ID,
                "emotion": {"emotion": _EPHEMERAL_EMOTION},
            }
            for category in ContentCategory:
                assert policy.is_allowed(category, ephemeral=True) is False
                assert policy.capture(category, payload, ephemeral=True) is False
            return {"conversation_id": str(status.conversation_id)}

    observations = asyncio.run(exercise())
    observations["content_records"] = len(content_sink.records)
    assert content_sink.records == []
    return observations


def _legacy_normal_chat_turn() -> dict[str, Any]:
    observations = _scenario_normal_chat_turn(logging_active=False)
    logging.getLogger("pda_agent_runtime.main_agent").info(
        "chat turn started turn=turn-535 user=%s", _USER_TEXT
    )
    logging.getLogger("pda_agent_runtime.provider_router").info(
        "llm request url=%s header=%s secret=%s path=%s result_sha256=%s",
        _RAW_URL,
        _HEADER_VALUE,
        _SECRET_VALUE,
        _ABS_PATH,
        _RESULT_SHA256,
    )
    logging.getLogger("pda_agent_runtime.reply_format").info(
        "reply parse raw=%s", _ASSISTANT_TEXT
    )
    return observations


def _legacy_tool_denial() -> dict[str, Any]:
    observations = _scenario_tool_denial()
    logger = logging.getLogger("pda_worker.chat_tools")
    logger.info(
        'tool call proposed args={"value":"%s","note":"%s","error":"%s"} '
        "result_sha256=%s",
        _TOOL_ARG_SECRET,
        _TOOL_RESULT_SECRET,
        _TOOL_ERROR_SECRET,
        _RESULT_SHA256,
    )
    logger.info(
        "tool call denied result=%s secret=%s path=%s url=%s header=%s",
        _TOOL_RESULT_SECRET,
        _SECRET_VALUE,
        _ABS_PATH,
        _RAW_URL,
        _HEADER_VALUE,
    )
    return observations


def _legacy_tool_timeout_unknown() -> dict[str, Any]:
    observations = _scenario_tool_timeout_unknown()
    logger = logging.getLogger("pda_worker.chat_tools")
    logger.info(
        'tool call timeout args={"value":"%s","note":"%s","error":"%s"} '
        "result=%s result_sha256=%s",
        _TOOL_ARG_SECRET,
        _TOOL_RESULT_SECRET,
        _TOOL_ERROR_SECRET,
        _TOOL_RESULT_SECRET,
        _RESULT_SHA256,
    )
    try:
        raise OSError(_TOOL_ERROR_SECRET)
    except OSError:
        logger.exception(
            "tool call failed error=%s secret=%s path=%s url=%s header=%s",
            _TOOL_ERROR_SECRET,
            _SECRET_VALUE,
            _ABS_PATH,
            _RAW_URL,
            _HEADER_VALUE,
        )
    logger.info("tool call unknown result=%s", _TOOL_RESULT_SECRET)
    return observations


def _legacy_jsonc_parts_error() -> dict[str, Any]:
    observations = _scenario_jsonc_parts_error()
    logging.getLogger("pda_agent_runtime.reply_format").info(
        "reply parse raw=%s secret=%s path=%s url=%s header=%s "
        "result_sha256=%s",
        _REPLY_RAW_TEXT,
        _SECRET_VALUE,
        _ABS_PATH,
        _RAW_URL,
        _HEADER_VALUE,
        _RESULT_SHA256,
    )
    return observations


def _legacy_widget_render_failure() -> dict[str, Any]:
    observations = _scenario_widget_render_failure()
    logging.getLogger("pda_mcp.widgets").info(
        "widget render_failed template=%s data=%s secret=%s path=%s url=%s "
        "header=%s result_sha256=%s",
        _TEMPLATE_SOURCE,
        _WIDGET_DATA,
        _SECRET_VALUE,
        _ABS_PATH,
        _RAW_URL,
        _HEADER_VALUE,
        _RESULT_SHA256,
    )
    return observations


def _legacy_streaming_cancellation() -> dict[str, Any]:
    observations = _scenario_streaming_cancellation(logging_active=False)
    logger = logging.getLogger("pda_api.realtime")
    logger.info("stream frame=%s", _STREAM_FRAME)
    logger.info("stream session closed")
    logger.info("stream session closed")
    logger.info(
        "secret=%s path=%s url=%s header=%s result_sha256=%s",
        _SECRET_VALUE,
        _ABS_PATH,
        _RAW_URL,
        _HEADER_VALUE,
        _RESULT_SHA256,
    )
    return observations


def _legacy_ephemeral_conversation() -> dict[str, Any]:
    observations = _scenario_ephemeral_conversation()
    logger = logging.getLogger("pda_persistence.ephemeral")
    logger.info(
        "ephemeral session entered content=%s reply=%s",
        _EPHEMERAL_CONTENT,
        _EPHEMERAL_REPLY,
    )
    logger.info(
        "ephemeral persona=%s prompt=%s personality=%s emotion=%s",
        _EPHEMERAL_PERSONA,
        _EPHEMERAL_SYSTEM_PROMPT,
        _EPHEMERAL_PERSONALITY,
        _EPHEMERAL_EMOTION,
    )
    logger.info(
        "ephemeral attachment=%s trace_id=%s span_id=%s turn_id=%s "
        "job_id=%s request_id=%s tool_call_id=%s",
        _EPHEMERAL_ATTACHMENT_ID,
        _EPHEMERAL_TRACE_ID,
        _EPHEMERAL_SPAN_ID,
        _EPHEMERAL_TURN_ID,
        _EPHEMERAL_JOB_ID,
        _EPHEMERAL_REQUEST_ID,
        _EPHEMERAL_TOOL_CALL_ID,
    )
    logger.info(
        "secret=%s path=%s url=%s header=%s result_sha256=%s",
        _SECRET_VALUE,
        _ABS_PATH,
        _RAW_URL,
        _HEADER_VALUE,
        _RESULT_SHA256,
    )
    return observations


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    name: str
    run_before: Callable[[], Mapping[str, Any]]
    run_after: Callable[[], Mapping[str, Any]]
    trace_expected: bool
    trace_id: str | None
    sensitive_values: tuple[str, ...]
    expected_events: frozenset[str]
    expected_counts: Mapping[str, int]
    requires_duration: bool = True


@dataclass(frozen=True, slots=True)
class ScenarioResult:
    name: str
    legacy_lines: tuple[str, ...]
    events: tuple[EventEnvelope, ...]
    console: str
    json_lines: tuple[str, ...]
    trace_expected: bool
    trace_id: str | None
    sensitive_values: tuple[str, ...]
    expected_events: frozenset[str]
    expected_counts: Mapping[str, int]
    requires_duration: bool
    observations: Mapping[str, Any]
    legacy_observations: Mapping[str, Any]

    @property
    def legacy_text(self) -> str:
        return "\n".join(self.legacy_lines)

    @property
    def json_text(self) -> str:
        return "\n".join(self.json_lines)

    @property
    def operational_text(self) -> str:
        return self.console + "\n" + self.json_text

    @property
    def event_names(self) -> tuple[str, ...]:
        return tuple(event.event for event in self.events)

    def count(self, event: str) -> int:
        return sum(1 for item in self.events if item.event == event)

    def events_named(self, event: str) -> list[EventEnvelope]:
        return [item for item in self.events if item.event == event]


_SCENARIO_SPECS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec(
        name="normal_chat_turn",
        run_before=_legacy_normal_chat_turn,
        run_after=_scenario_normal_chat_turn,
        trace_expected=True,
        trace_id=_TRACE_IDS["normal_chat_turn"],
        sensitive_values=(
            _USER_TEXT,
            _ASSISTANT_TEXT,
            _SECRET_VALUE,
            _ABS_PATH,
            _RAW_URL,
            _HEADER_VALUE,
            _RESULT_SHA256,
        ),
        expected_events=frozenset(
            {
                CHAT_TURN_QUEUED_EVENT,
                CHAT_TURN_STARTED_EVENT,
                CHAT_ATTEMPT_STARTED_EVENT,
                CHAT_DELTA_EVENT,
                CHAT_VOICE_EVENT,
                CHAT_TURN_COMPLETED_EVENT,
                LLM_REQUEST_STARTED,
                LLM_REQUEST_FIRST_TOKEN,
                LLM_REQUEST_FINISHED,
                "reply.parse.finished",
            }
        ),
        expected_counts={
            CHAT_TURN_QUEUED_EVENT: 1,
            CHAT_TURN_STARTED_EVENT: 1,
            CHAT_ATTEMPT_STARTED_EVENT: 1,
            CHAT_DELTA_EVENT: 1,
            CHAT_VOICE_EVENT: 1,
            CHAT_TURN_COMPLETED_EVENT: 1,
            CHAT_TURN_FAILED_EVENT: 0,
            CHAT_TURN_CANCELLED_EVENT: 0,
            LLM_REQUEST_STARTED: 1,
            LLM_REQUEST_FIRST_TOKEN: 1,
            LLM_REQUEST_FINISHED: 1,
            "reply.parse.finished": 1,
        },
        requires_duration=True,
    ),
    ScenarioSpec(
        name="tool_denial",
        run_before=_legacy_tool_denial,
        run_after=_scenario_tool_denial,
        trace_expected=True,
        trace_id=_TRACE_IDS["tool_denial"],
        sensitive_values=(
            _TOOL_ARG_SECRET,
            _TOOL_RESULT_SECRET,
            _TOOL_ERROR_SECRET,
            _SECRET_VALUE,
            _ABS_PATH,
            _RAW_URL,
            _HEADER_VALUE,
            _RESULT_SHA256,
        ),
        expected_events=frozenset(
            {
                TOOL_CALL_PROPOSED_EVENT,
                TOOL_CALL_DENIED_EVENT,
                TOOL_CALL_CLAIMED_EVENT,
                TOOL_CALL_FINISHED_EVENT,
                TOOL_CALL_SUMMARY_EVENT,
            }
        ),
        expected_counts={
            TOOL_CALL_PROPOSED_EVENT: 2,
            TOOL_CALL_DENIED_EVENT: 1,
            TOOL_CALL_CLAIMED_EVENT: 1,
            TOOL_CALL_FINISHED_EVENT: 1,
            TOOL_CALL_SUMMARY_EVENT: 2,
        },
        requires_duration=True,
    ),
    ScenarioSpec(
        name="tool_timeout_unknown",
        run_before=_legacy_tool_timeout_unknown,
        run_after=_scenario_tool_timeout_unknown,
        trace_expected=True,
        trace_id=_TRACE_IDS["tool_timeout_unknown"],
        sensitive_values=(
            _TOOL_ARG_SECRET,
            _TOOL_RESULT_SECRET,
            _TOOL_ERROR_SECRET,
            _SECRET_VALUE,
            _ABS_PATH,
            _RAW_URL,
            _HEADER_VALUE,
            _RESULT_SHA256,
        ),
        expected_events=frozenset(
            {
                TOOL_CALL_PROPOSED_EVENT,
                TOOL_CALL_CLAIMED_EVENT,
                TOOL_CALL_FINISHED_EVENT,
                TOOL_CALL_SUMMARY_EVENT,
            }
        ),
        expected_counts={
            TOOL_CALL_PROPOSED_EVENT: 2,
            TOOL_CALL_CLAIMED_EVENT: 2,
            TOOL_CALL_FINISHED_EVENT: 2,
            TOOL_CALL_SUMMARY_EVENT: 2,
        },
        requires_duration=True,
    ),
    ScenarioSpec(
        name="jsonc_parts_error",
        run_before=_legacy_jsonc_parts_error,
        run_after=_scenario_jsonc_parts_error,
        trace_expected=True,
        trace_id=_TRACE_IDS["jsonc_parts_error"],
        sensitive_values=(
            _REPLY_RAW_TEXT,
            _SECRET_VALUE,
            _ABS_PATH,
            _RAW_URL,
            _HEADER_VALUE,
            _RESULT_SHA256,
        ),
        expected_events=frozenset({"reply.parse.finished"}),
        expected_counts={"reply.parse.finished": 1},
        requires_duration=False,
    ),
    ScenarioSpec(
        name="widget_render_failure",
        run_before=_legacy_widget_render_failure,
        run_after=_scenario_widget_render_failure,
        trace_expected=True,
        trace_id=_TRACE_IDS["widget_render_failure"],
        sensitive_values=(
            _TEMPLATE_SOURCE,
            _WIDGET_DATA,
            _SECRET_VALUE,
            _ABS_PATH,
            _RAW_URL,
            _HEADER_VALUE,
            _RESULT_SHA256,
        ),
        expected_events=frozenset({"widget.render.failed"}),
        expected_counts={"widget.render.failed": 2},
        requires_duration=True,
    ),
    ScenarioSpec(
        name="streaming_cancellation",
        run_before=_legacy_streaming_cancellation,
        run_after=_scenario_streaming_cancellation,
        trace_expected=True,
        trace_id=_TRACE_IDS["streaming_cancellation"],
        sensitive_values=(
            _STREAM_FRAME,
            _SECRET_VALUE,
            _ABS_PATH,
            _RAW_URL,
            _HEADER_VALUE,
            _RESULT_SHA256,
        ),
        expected_events=frozenset(
            {STREAM_SESSION_STARTED, STREAM_SESSION_CANCELLED}
        ),
        expected_counts={
            STREAM_SESSION_STARTED: 1,
            STREAM_SESSION_CANCELLED: 1,
            STREAM_SESSION_FINISHED: 0,
            STREAM_SESSION_FAILED: 0,
        },
        requires_duration=True,
    ),
    ScenarioSpec(
        name="ephemeral_conversation",
        run_before=_legacy_ephemeral_conversation,
        run_after=_scenario_ephemeral_conversation,
        trace_expected=False,
        trace_id=None,
        sensitive_values=(
            _EPHEMERAL_CONTENT,
            _EPHEMERAL_REPLY,
            _EPHEMERAL_PERSONA,
            _EPHEMERAL_SYSTEM_PROMPT,
            _EPHEMERAL_PERSONALITY,
            _EPHEMERAL_EMOTION,
            _EPHEMERAL_ATTACHMENT_ID,
            _EPHEMERAL_TRACE_ID,
            _EPHEMERAL_SPAN_ID,
            _EPHEMERAL_TURN_ID,
            _EPHEMERAL_JOB_ID,
            _EPHEMERAL_REQUEST_ID,
            _EPHEMERAL_TOOL_CALL_ID,
            _SECRET_VALUE,
            _ABS_PATH,
            _RAW_URL,
            _HEADER_VALUE,
            _RESULT_SHA256,
        ),
        expected_events=frozenset(
            {
                EPHEMERAL_SESSION_ENTERED,
                EPHEMERAL_SESSION_EXITED,
                EPHEMERAL_CLEANUP_FINISHED,
            }
        ),
        expected_counts={
            EPHEMERAL_SESSION_ENTERED: 2,
            EPHEMERAL_SESSION_EXITED: 1,
            EPHEMERAL_CLEANUP_FINISHED: 1,
        },
        requires_duration=True,
    ),
)


def _run_scenario(spec: ScenarioSpec) -> ScenarioResult:
    clear_trace()
    shutdown_logging(timeout=2.0)
    with _legacy_stdlib_capture() as legacy_stream:
        _emit_legacy_noise()
        legacy_observations = dict(spec.run_before())
    legacy_lines = tuple(legacy_stream.getvalue().splitlines())

    clear_trace()
    shutdown_logging(timeout=2.0)
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(
            level="info",
            stream=stream,
            extra_sinks=(sink,),
            # TestClient's own HTTP client logs raw URLs at info; it is a test
            # transport artifact, not a PDA readiness log path.
            third_party_levels={"httpx2": "warning"},
        )
    )
    try:
        _emit_noise_probes()
        observations = dict(spec.run_after())
    finally:
        shutdown_logging(timeout=2.0)
        clear_trace()
    events = tuple(sink.events)
    console = stream.getvalue()
    json_lines = tuple(event.to_json() for event in events)
    return ScenarioResult(
        name=spec.name,
        legacy_lines=legacy_lines,
        events=events,
        console=console,
        json_lines=json_lines,
        trace_expected=spec.trace_expected,
        trace_id=spec.trace_id,
        sensitive_values=spec.sensitive_values,
        expected_events=spec.expected_events,
        expected_counts=spec.expected_counts,
        requires_duration=spec.requires_duration,
        observations=observations,
        legacy_observations=legacy_observations,
    )


@pytest.fixture(scope="module")
def scenario_results() -> tuple[ScenarioResult, ...]:
    return tuple(_run_scenario(spec) for spec in _SCENARIO_SPECS)


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()


def test_harness_executes_all_seven_scenarios_before_and_after(
    scenario_results: tuple[ScenarioResult, ...],
) -> None:
    assert {result.name for result in scenario_results} == {
        "normal_chat_turn",
        "tool_denial",
        "tool_timeout_unknown",
        "jsonc_parts_error",
        "widget_render_failure",
        "streaming_cancellation",
        "ephemeral_conversation",
    }
    assert len(scenario_results) == 7
    for result in scenario_results:
        assert result.legacy_lines
        assert any(
            line.startswith("INFO uvicorn.error ")
            for line in result.legacy_lines
        )
        assert any(
            line.startswith("INFO aiosqlite ") for line in result.legacy_lines
        )
        assert result.events
        assert result.console.strip()
        assert result.json_lines
        assert not any(
            _parse_envelope_line(line) is not None
            for line in result.legacy_lines
        )
        for line in result.json_lines:
            payload = _parse_envelope_line(line)
            assert payload is not None
            assert list(payload) == list(ENVELOPE_FIELD_ORDER)


def test_before_baseline_executes_the_same_scenario_actions(
    scenario_results: tuple[ScenarioResult, ...],
) -> None:
    for result in scenario_results:
        if result.name == "ephemeral_conversation":
            assert result.legacy_observations["content_records"] == 0
            assert result.observations["content_records"] == 0
            assert "conversation_id" in result.legacy_observations
            assert "conversation_id" in result.observations
        else:
            assert result.legacy_observations == result.observations, (
                result.name
            )


def test_reconstructability_after_events_share_trace_and_envelope_fields(
    scenario_results: tuple[ScenarioResult, ...],
) -> None:
    for result in scenario_results:
        names = set(result.event_names)
        assert result.expected_events <= names, result.name
        for event_name, expected_count in result.expected_counts.items():
            assert result.count(event_name) == expected_count, (
                result.name,
                event_name,
            )
        for event in result.events:
            assert event.schema_version == SCHEMA_VERSION == 1
            assert event.component
            assert event.event
            assert event.outcome
            assert event.reason is None or _SAFE_REASON_RE.fullmatch(
                event.reason
            )
            if event.duration_ms is not None:
                assert isinstance(event.duration_ms, int)
                assert event.duration_ms >= 0

        if result.trace_expected:
            assert result.trace_id is not None
            trace_ids: set[object] = set()
            for event in result.events:
                assert isinstance(event.trace, dict), (
                    result.name,
                    event.event,
                )
                assert event.trace.get("trace_id") == result.trace_id, (
                    result.name,
                    event.event,
                    event.trace,
                )
                trace_ids.add(event.trace["trace_id"])
            assert trace_ids == {result.trace_id}, result.name
            assert result.trace_id in result.json_text
            assert "schema_version" not in result.legacy_text
        else:
            for event in result.events:
                assert event.trace == {}
            assert "trace_id" not in result.json_text
            assert "trace_id" not in result.console

        if result.requires_duration:
            assert any(
                isinstance(event.duration_ms, int) for event in result.events
            ), result.name


def test_noise_reduction_after_suppresses_keepalive_readiness_and_noop(
    scenario_results: tuple[ScenarioResult, ...],
) -> None:
    for result in scenario_results:
        legacy_text = result.legacy_text
        assert "keepalive" in legacy_text
        assert "/health/ready" in legacy_text
        assert "no-op" in legacy_text

        after_text = result.operational_text
        assert "keepalive" not in after_text
        assert "/health/ready" not in after_text
        assert "no-op" not in after_text
        assert not [
            event for event in result.events if event.event == "api.http.request"
        ]
        assert not [
            event for event in result.events if event.outcome == "noop"
        ]
        assert not [
            event
            for event in result.events
            if event.component in {"uvicorn", "aiosqlite"}
        ]


def test_noise_probes_after_are_suppressed_at_info_while_legacy_logs_them() -> (
    None
):
    with _legacy_stdlib_capture() as legacy_stream:
        _emit_legacy_noise()
    legacy_text = legacy_stream.getvalue()
    for marker in (
        "keepalive",
        "/health/ready",
        "no-op",
        "aiosqlite readiness poll",
        "> PING '' [0 bytes]",
    ):
        assert marker in legacy_text

    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(
            level="info",
            stream=stream,
            extra_sinks=(sink,),
            # TestClient's own HTTP client logs raw URLs at info; it is a test
            # transport artifact, not a PDA readiness log path.
            third_party_levels={"httpx2": "warning"},
        )
    )
    try:
        _emit_noise_probes()
    finally:
        shutdown_logging(timeout=2.0)
    after_text = stream.getvalue() + "\n" + "\n".join(
        event.to_json() for event in sink.events
    )
    for marker in ("keepalive", "/health/ready", "no-op"):
        assert marker not in after_text
    assert sink.events == []


def test_after_operational_logs_never_leak_sensitive_values(
    scenario_results: tuple[ScenarioResult, ...],
) -> None:
    for result in scenario_results:
        after_text = result.operational_text
        for value in result.sensitive_values:
            assert value not in after_text, (result.name, value)
        for event in result.events:
            assert "result_sha256" not in event.fields, (
                result.name,
                event.event,
            )
        assert _RESULT_SHA256 not in after_text
        sanitized_after = after_text.replace(
            "result_sha256=-", ""
        ).replace("result_sha256=<redacted-hash>", "")
        assert "result_sha256=" not in sanitized_after
        assert "Authorization:" not in after_text
        assert "Bearer " not in after_text


def test_legacy_before_logs_expose_sensitive_values_and_noise(
    scenario_results: tuple[ScenarioResult, ...],
) -> None:
    for result in scenario_results:
        legacy_text = result.legacy_text
        for value in result.sensitive_values:
            assert value in legacy_text, (result.name, value)
        assert "keepalive" in legacy_text
        assert "/health/ready" in legacy_text
        assert "no-op" in legacy_text


def test_ephemeral_scenario_has_zero_trace_ids_and_zero_content_persistence(
    scenario_results: tuple[ScenarioResult, ...],
) -> None:
    result = next(
        item
        for item in scenario_results
        if item.name == "ephemeral_conversation"
    )
    assert result.trace_expected is False
    assert result.events
    for event in result.events:
        assert event.trace == {}
    assert "trace_id" not in result.json_text
    assert "trace_id" not in result.console
    assert result.observations["content_records"] == 0
    conversation_id = result.observations.get("conversation_id")
    if isinstance(conversation_id, str):
        assert conversation_id not in result.operational_text
    for value in result.sensitive_values:
        assert value not in result.operational_text


def test_scenario_specific_observable_contracts(
    scenario_results: tuple[ScenarioResult, ...],
) -> None:
    by_name = {result.name: result for result in scenario_results}

    chat = by_name["normal_chat_turn"]
    completed = chat.events_named(CHAT_TURN_COMPLETED_EVENT)
    assert len(completed) == 1
    terminal = completed[0]
    assert terminal.outcome == "ok"
    assert terminal.fields["wall_ms"] == terminal.duration_ms
    assert terminal.fields["parallel_overlap_ms"] == max(
        0, terminal.fields["child_sum_ms"] - terminal.fields["wall_ms"]
    )
    reply = chat.events_named("reply.parse.finished")[0]
    assert reply.outcome == "ok"
    assert reply.fields["recovery_path"] == "json_ok"

    denial = by_name["tool_denial"]
    denied = denial.events_named(TOOL_CALL_DENIED_EVENT)
    assert len(denied) == 1
    assert denied[0].outcome == "denied"
    assert denied[0].reason == "immutable_deny"
    denial_summaries = [
        event
        for event in denial.events_named(TOOL_CALL_SUMMARY_EVENT)
        if event.fields.get("outcome") == "denied"
    ]
    assert len(denial_summaries) == 1
    assert denial_summaries[0].fields["effect_class"] == "write"
    assert denial_summaries[0].fields["tool_call_id"] == "call-deny-535"
    assert denial.count(TOOL_CALL_CLAIMED_EVENT) == 1
    assert denial.count(TOOL_CALL_FINISHED_EVENT) == 1
    assert denial.observations["executed_count"] == 1

    outcome_case = by_name["tool_timeout_unknown"]
    finished = outcome_case.events_named(TOOL_CALL_FINISHED_EVENT)
    assert len(finished) == 2
    assert {event.outcome for event in finished} == {"timeout", "unknown"}
    timeout_event = next(
        event for event in finished if event.outcome == "timeout"
    )
    unknown_event = next(
        event for event in finished if event.outcome == "unknown"
    )
    assert timeout_event.reason == "tool_timeout"
    assert timeout_event.fields["unknown_reason"] == "timeout"
    assert unknown_event.reason == "tool_adapter_failed"
    assert unknown_event.fields["unknown_reason"] == "adapter_error"
    assert not tool_outcome_allows_automatic_retry(ToolOutcome.TIMEOUT)
    assert not tool_outcome_allows_automatic_retry(ToolOutcome.UNKNOWN)
    call_ids = outcome_case.observations["tool_call_ids"]
    assert isinstance(call_ids, tuple)
    for call_id in call_ids:
        assert (
            sum(
                1
                for event in finished
                if event.fields.get("tool_call_id") == call_id
            )
            == 1
        )
        summaries = [
            event
            for event in outcome_case.events_named(TOOL_CALL_SUMMARY_EVENT)
            if event.fields.get("tool_call_id") == call_id
        ]
        assert len(summaries) == 1

    reply_case = by_name["jsonc_parts_error"]
    parse_event = reply_case.events_named("reply.parse.finished")[0]
    assert parse_event.fields["parts_error"] is True
    assert parse_event.fields["recovery_path"] == "parts_error_text_fallback"
    assert parse_event.reason == "parts_error_text_fallback"
    assert parse_event.outcome == "fallback"
    assert parse_event.level.value == "warning"

    widget = by_name["widget_render_failure"]
    failed = widget.events_named("widget.render.failed")
    assert len(failed) == 2
    assert {event.fields["stage"] for event in failed} == {"lookup", "render"}
    assert {event.fields["reason"] for event in failed} == {
        "widget_not_found",
        "render_syntax_error",
    }
    assert all(event.outcome == "failed" for event in failed)
    assert all(event.fields["reason"] != "render_failed" for event in failed)

    stream_case = by_name["streaming_cancellation"]
    assert stream_case.count(STREAM_SESSION_STARTED) == 1
    assert stream_case.count(STREAM_SESSION_CANCELLED) == 1
    assert stream_case.count(STREAM_SESSION_FINISHED) == 0
    assert STREAM_SESSION_FAILED not in stream_case.event_names
    assert "stream.session.closed" not in stream_case.event_names
    cancelled = stream_case.events_named(STREAM_SESSION_CANCELLED)[0]
    assert cancelled.outcome == "cancelled"
    assert cancelled.reason == "client_cancelled"
    assert cancelled.fields["wall_ms"] == cancelled.duration_ms

    ephemeral = by_name["ephemeral_conversation"]
    assert ephemeral.count(EPHEMERAL_SESSION_ENTERED) == 2
    assert ephemeral.count(EPHEMERAL_SESSION_EXITED) == 1
    assert ephemeral.count(EPHEMERAL_CLEANUP_FINISHED) == 1
    assert all(event.component == "ephemeral" for event in ephemeral.events)
