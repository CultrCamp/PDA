"""Chat turn lifecycle and single terminal summary logging (LOG-23, spec §9).

Covers the ``chat.turn.*`` / ``chat.attempt.started`` / ``chat.delta`` /
``chat.voice`` / ``chat.part`` lifecycle linked by ``turn_id``, the single
``emit_once`` terminal summary separating ``wall_ms`` from ``child_sum_ms`` and
``parallel_overlap_ms``, failure stages, safe reason codes and raw-content
privacy.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import threading
from collections.abc import AsyncGenerator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import (
    CHAT_ATTEMPT_STARTED_EVENT,
    CHAT_DELTA_EVENT,
    CHAT_PART_EVENT,
    CHAT_TURN_CANCELLED_EVENT,
    CHAT_TURN_CLAIMED_EVENT,
    CHAT_TURN_COMPLETED_EVENT,
    CHAT_TURN_FAILED_EVENT,
    CHAT_TURN_QUEUED_EVENT,
    CHAT_TURN_STARTED_EVENT,
    CHAT_VOICE_EVENT,
    ChatTurnLifecycle,
    MainAgent,
    render_worker_turn_metrics,
    reset_worker_turn_metrics,
)
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace, trace_scope
from pda_logging.testing import (
    FakeMonotonicClock,
    MemoryCaptureSink,
    isolated_trace_context,
    make_trace,
)
from pda_mcp.widgets import WidgetRenderError
from pda_persistence.chat import ChatUnavailable
from pda_persistence.postgres import PostgresChat
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCompleted,
    LLMEvent,
    LLMProvider,
    LLMRateLimited,
    LLMRequest,
    LLMToolCall,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_security.tools import ToolError
from pda_worker.chat import ChatWorker
from test_chat_worker import (
    _FakeStore,
    _fresh_slot_worker,
    _QueuedCancelStore,
    _running_claim,
    _UnconfirmedCancelStreamingProvider,
)

_TERMINAL_EVENTS = {
    CHAT_TURN_COMPLETED_EVENT,
    CHAT_TURN_FAILED_EVENT,
    CHAT_TURN_CANCELLED_EVENT,
}
_TERMINAL_FIELDS = {
    "wall_ms",
    "child_sum_ms",
    "parallel_overlap_ms",
    "attempts",
    "tool_calls",
    "deltas",
    "voice_deltas",
    "parts",
    "queue_wait_ms",
    "ttft_ms",
    "first_delta_ms",
    "last_delta_ms",
    "persist_ms",
    "outcome",
    "reason",
    "failure_stage",
    "cancelled",
}
_DELTA_FIELDS = {
    "delta_count",
    "chars",
    "bytes",
    "first_delta_ms",
    "last_delta_ms",
}
_PART_FIELDS = {
    "part_count",
    "position",
    "part_type",
    "chars",
    "bytes",
    "first_delta_ms",
    "last_delta_ms",
}
_SAFE_REASON = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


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
    configure_logging(
        LoggingRuntimeConfig(
            level="debug",
            stream=stream,
            extra_sinks=(sink,),
        )
    )
    yield sink, stream


class _ErrorProvider:
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({"mock-text"}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        if False:
            yield LLMCompleted(request.request_id)
        raise self._error

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


class _HangingProvider:
    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({"mock-text"}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        if False:
            yield LLMCompleted(request.request_id)
        await asyncio.Future()

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


class _FailingFinishStore(_FakeStore):
    async def finish(
        self,
        claim: Any,
        event_type: Any,
        *,
        reply: Any = None,
        code: Any = None,
        parts: Any = (),
    ) -> None:
        del claim, event_type, reply, code, parts
        raise ChatUnavailable


class _FailingRenewStore(_FakeStore):
    async def renew_lease(self, claim: Any) -> bool:
        del claim
        raise ChatUnavailable


def _worker(
    tmp_path: Path,
    owner: UUID,
    store: _FakeStore,
    provider: object,
    *,
    max_model_steps: int = 4,
    max_tool_calls: int = 8,
    lease_renew_interval_seconds: float = 2.0,
) -> ChatWorker:
    gateway = LLMGateway(
        cast(LLMProvider, provider),
        slot_store=LLMSlotStore.initialize(
            tmp_path / f"slot-{uuid4()}",
            subscription_id=owner,
        ),
        timeout_seconds=2,
    )
    return ChatWorker(
        cast(PostgresChat, store),
        MainAgent(
            gateway,
            "mock-text",
            max_model_steps=max_model_steps,
            max_tool_calls=max_tool_calls,
        ),
        owner,
        lease_renew_interval_seconds=lease_renew_interval_seconds,
    )


def _serialized(sink: MemoryCaptureSink, stream: io.StringIO) -> str:
    return json.dumps(sink.dicts, ensure_ascii=False) + stream.getvalue()


def _terminal_events(sink: MemoryCaptureSink) -> list[Any]:
    return [event for event in sink.events if event.event in _TERMINAL_EVENTS]


def test_chat_turn_lifecycle_monotonic_timing_and_single_terminal_summary(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    clock = FakeMonotonicClock(1000.0)
    lifecycle = ChatTurnLifecycle(turn_id="turn-516", clock=clock)
    chat_raw = "CHAT_RAW_DELTA_516_ALPHA"
    voice_raw = "VOICE_RAW_DELTA_516_BETA"

    with isolated_trace_context(
        make_trace(turn_id="turn-516", request_id="request-516")
    ):
        lifecycle.mark_queued()
        clock.advance_ms(25)
        lifecycle.mark_started()
        with (
            trace_scope(attempt=0, retry_index=0),
            lifecycle.attempt_span(attempt=0, retry_index=0),
        ):
            clock.advance_ms(40)
            lifecycle.record_first_token()
            clock.advance_ms(60)
        with lifecycle.tool_span():
            clock.advance_ms(50)
        lifecycle.record_delta("chat", chat_raw)
        clock.advance_ms(10)
        lifecycle.record_delta("voice", voice_raw)
        with lifecycle.persist_span():
            clock.advance_ms(20)
        assert lifecycle.finish(outcome="ok") is True
        assert lifecycle.finish(outcome="failed", reason="llm_failed") is False
        assert (
            lifecycle.finish(outcome="cancelled", cancelled=True) is False
        )

    events = [event for event in sink.events if event.component == "chat"]
    names = [event.event for event in events]
    assert names == [
        CHAT_TURN_QUEUED_EVENT,
        CHAT_TURN_STARTED_EVENT,
        CHAT_ATTEMPT_STARTED_EVENT,
        CHAT_DELTA_EVENT,
        CHAT_VOICE_EVENT,
        CHAT_TURN_COMPLETED_EVENT,
    ]
    for event in events:
        assert event.trace is not None
        assert event.trace.get("turn_id") == "turn-516"
        assert event.trace.get("request_id") == "request-516"
        assert isinstance(event.duration_ms, int)
        assert event.duration_ms >= 0

    started = sink.find(event=CHAT_TURN_STARTED_EVENT)[0]
    assert started.fields["queue_wait_ms"] == 25
    assert started.duration_ms == 25

    attempt = sink.find(event=CHAT_ATTEMPT_STARTED_EVENT)[0]
    assert attempt.trace is not None
    assert attempt.trace.get("attempt") == 0
    assert attempt.trace.get("retry_index") == 0
    assert attempt.fields == {"attempt": 0, "retry_index": 0}

    chat_delta = sink.find(event=CHAT_DELTA_EVENT)[0]
    assert set(chat_delta.fields) == _DELTA_FIELDS
    assert chat_delta.fields["delta_count"] == 1
    assert chat_delta.fields["chars"] == len(chat_raw)
    assert chat_delta.fields["bytes"] == len(chat_raw.encode("utf-8"))
    assert chat_delta.fields["first_delta_ms"] == 150
    assert chat_delta.fields["last_delta_ms"] == 150
    assert chat_delta.duration_ms == 150

    voice_delta = sink.find(event=CHAT_VOICE_EVENT)[0]
    assert set(voice_delta.fields) == _DELTA_FIELDS
    assert voice_delta.fields["delta_count"] == 1
    assert voice_delta.fields["chars"] == len(voice_raw)
    assert voice_delta.fields["bytes"] == len(voice_raw.encode("utf-8"))
    assert voice_delta.fields["first_delta_ms"] == 150
    assert voice_delta.fields["last_delta_ms"] == 160
    assert voice_delta.duration_ms == 160

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    completed = terminal[0]
    assert completed.event == CHAT_TURN_COMPLETED_EVENT
    assert completed.outcome == "ok"
    assert completed.reason is None
    assert completed.duration_ms == 180
    fields = completed.fields
    assert _TERMINAL_FIELDS <= set(fields)
    assert fields["wall_ms"] == 180
    assert fields["child_sum_ms"] == 170
    assert fields["parallel_overlap_ms"] == 0
    assert fields["parallel_overlap_ms"] == max(
        0, fields["child_sum_ms"] - fields["wall_ms"]
    )
    assert fields["attempts"] == 1
    assert fields["tool_calls"] == 1
    assert fields["deltas"] == 1
    assert fields["voice_deltas"] == 1
    assert fields["parts"] == 0
    assert fields["queue_wait_ms"] == 25
    assert fields["ttft_ms"] == 40
    assert fields["first_delta_ms"] == 150
    assert fields["last_delta_ms"] == 160
    assert fields["persist_ms"] == 20
    assert fields["outcome"] == "ok"
    assert fields["reason"] is None
    assert fields["failure_stage"] is None
    assert fields["cancelled"] is False

    serialized = _serialized(sink, stream)
    assert chat_raw not in serialized
    assert voice_raw not in serialized


def test_terminal_summary_reports_parallel_overlap_for_overlapping_child_spans(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(50.0)
    lifecycle = ChatTurnLifecycle(turn_id="turn-overlap", clock=clock)
    with isolated_trace_context(
        make_trace(turn_id="turn-overlap", request_id="request-overlap")
    ):
        lifecycle.mark_queued()
        lifecycle.mark_started()
        with lifecycle.attempt_span(attempt=0, retry_index=0):
            clock.advance_ms(100)
            with lifecycle.tool_span():
                clock.advance_ms(100)
        clock.advance_ms(20)
        assert lifecycle.finish(outcome="ok") is True

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    fields = terminal[0].fields
    assert fields["wall_ms"] == 220
    assert fields["child_sum_ms"] == 300
    assert fields["parallel_overlap_ms"] == 80
    assert fields["parallel_overlap_ms"] >= 0
    assert fields["parallel_overlap_ms"] == max(
        0, fields["child_sum_ms"] - fields["wall_ms"]
    )
    assert fields["attempts"] == 1
    assert fields["tool_calls"] == 1


def test_terminal_summary_emits_once_under_duplicate_and_cancel_races(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(10.0)
    with isolated_trace_context(
        make_trace(turn_id="turn-race", request_id="request-race")
    ):
        lifecycle = ChatTurnLifecycle(turn_id="turn-race", clock=clock)
        lifecycle.mark_queued()
        lifecycle.mark_started()
        barrier = threading.Barrier(4)
        contexts = [copy_context() for _ in range(4)]

        def finish(index: int) -> bool:
            barrier.wait()
            context = contexts[index]
            if index % 2 == 0:
                return context.run(lifecycle.finish, outcome="ok")
            return context.run(
                lifecycle.finish,
                outcome="cancelled",
                reason="cancelled",
                cancelled=True,
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(finish, range(4)))
        assert sum(1 for result in results if result) == 1

        reentrant = ChatTurnLifecycle(turn_id="turn-race", clock=clock)
        reentrant.mark_queued()
        reentrant.mark_started()
        assert (
            reentrant.finish(
                outcome="failed",
                reason="llm_failed",
                failure_stage="llm",
            )
            is False
        )

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    assert terminal[0].component == "chat"
    assert terminal[0].trace is not None
    assert terminal[0].trace.get("turn_id") == "turn-race"


def test_worker_emits_full_turn_lifecycle_without_raw_text(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    chat_raw = "CHAT_RAW_REPLY_516_GAMMA"
    voice_raw = "VOICE_RAW_REPLY_516_DELTA"
    user_raw = "USER_RAW_REQUEST_516_EPSILON"
    claim = _running_claim()
    store = _FakeStore(claim_result=claim, history=[("user", user_raw)])
    provider = MockLLMProvider(
        model="mock-text",
        deltas=(
            f'{{"version":1,"chat":"{chat_raw}",',
            f'"voice":"{voice_raw}","parts":[{{"type":"text","text":"{chat_raw}"}}]}}',
        ),
    )
    owner = uuid4()
    worker = _worker(tmp_path, owner, store, provider)

    assert asyncio.run(worker.tick()) is True
    assert store.finished == [("chat.completed", chat_raw, None)]

    names = [event.event for event in sink.events if event.component == "chat"]
    for required in (
        CHAT_TURN_CLAIMED_EVENT,
        CHAT_TURN_STARTED_EVENT,
        CHAT_ATTEMPT_STARTED_EVENT,
        CHAT_DELTA_EVENT,
        CHAT_VOICE_EVENT,
        CHAT_PART_EVENT,
        CHAT_TURN_COMPLETED_EVENT,
    ):
        assert required in names
    assert names.count(CHAT_TURN_CLAIMED_EVENT) == 1
    assert CHAT_TURN_QUEUED_EVENT not in names

    turn_id = str(claim.turn.id)
    request_id = str(claim.request_id)
    for event in sink.events:
        if event.component != "chat":
            continue
        assert event.trace is not None
        assert event.trace.get("turn_id") == turn_id
        assert event.trace.get("request_id") == request_id
        assert event.trace.get("job_id") == turn_id
        assert isinstance(event.duration_ms, int)
        assert event.duration_ms >= 0

    for event_name in (
        CHAT_ATTEMPT_STARTED_EVENT,
        CHAT_DELTA_EVENT,
        CHAT_VOICE_EVENT,
    ):
        for event in sink.find(event=event_name):
            assert event.trace is not None
            assert event.trace.get("attempt") == 0
            assert event.trace.get("retry_index") is None

    for event in sink.find(event=CHAT_DELTA_EVENT) + sink.find(
        event=CHAT_VOICE_EVENT
    ):
        assert set(event.fields) == _DELTA_FIELDS
        assert event.fields["delta_count"] == 1
        assert event.fields["chars"] > 0
        assert event.fields["bytes"] >= event.fields["chars"]
        assert event.fields["last_delta_ms"] >= event.fields["first_delta_ms"] >= 0

    parts = sink.find(event=CHAT_PART_EVENT)
    assert parts
    for event in parts:
        assert set(event.fields) == _PART_FIELDS
        assert event.fields["part_type"] == "text"
        assert event.fields["chars"] > 0
        assert event.fields["part_count"] == len(parts)

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    completed = terminal[0]
    assert completed.event == CHAT_TURN_COMPLETED_EVENT
    fields = completed.fields
    assert _TERMINAL_FIELDS <= set(fields)
    assert fields["attempts"] >= 1
    assert fields["tool_calls"] == 0
    assert fields["deltas"] >= 1
    assert fields["voice_deltas"] >= 1
    assert fields["parts"] == len(parts)
    assert fields["queue_wait_ms"] >= 0
    assert fields["ttft_ms"] >= 0
    assert fields["first_delta_ms"] >= 0
    assert fields["last_delta_ms"] >= fields["first_delta_ms"]
    assert fields["persist_ms"] >= 0
    assert fields["wall_ms"] >= 0
    assert fields["child_sum_ms"] >= 0
    assert fields["parallel_overlap_ms"] == max(
        0, fields["child_sum_ms"] - fields["wall_ms"]
    )
    assert fields["outcome"] == "ok"
    assert fields["reason"] is None
    assert fields["failure_stage"] is None
    assert fields["cancelled"] is False
    assert completed.duration_ms == fields["wall_ms"]

    serialized = _serialized(sink, stream)
    for sentinel in (chat_raw, voice_raw, user_raw):
        assert sentinel not in serialized


def test_worker_claim_emits_claimed_and_no_duplicate_queued(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    claim = _running_claim()
    store = _FakeStore(claim_result=claim, history=[("user", "synthetic")])
    provider = MockLLMProvider(model="mock-text", deltas=("reply",))
    worker = _worker(tmp_path, uuid4(), store, provider)

    assert asyncio.run(worker.tick()) is True

    names = [event.event for event in sink.events if event.component == "chat"]
    assert names.count(CHAT_TURN_CLAIMED_EVENT) == 1
    assert names.count(CHAT_TURN_QUEUED_EVENT) == 0


def test_worker_cancel_race_emits_single_cancelled_terminal_summary(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner = uuid4()
    claim = _running_claim()
    store = _QueuedCancelStore(
        [claim],
        cancel_after_deltas={claim.turn.id: 1},
    )
    slot_dir = tmp_path / "cancel-slot"
    LLMSlotStore.initialize(slot_dir, subscription_id=owner)
    provider = _UnconfirmedCancelStreamingProvider(("첫 조각 ", "둘째 조각 "))
    worker = _fresh_slot_worker(
        slot_dir,
        store,
        owner_id=owner,
        provider=provider,
    )

    assert asyncio.run(worker.tick()) is True
    assert store.finished == [("chat.cancelled", None, None)]

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    cancelled = terminal[0]
    assert cancelled.event == CHAT_TURN_CANCELLED_EVENT
    assert cancelled.outcome == "cancelled"
    assert cancelled.reason == "cancelled"
    fields = cancelled.fields
    assert _TERMINAL_FIELDS <= set(fields)
    assert fields["outcome"] == "cancelled"
    assert fields["reason"] == "cancelled"
    assert fields["cancelled"] is True
    assert fields["failure_stage"] is None
    assert fields["deltas"] >= 1
    assert fields["parallel_overlap_ms"] == max(
        0, fields["child_sum_ms"] - fields["wall_ms"]
    )


def test_failed_llm_turn_records_llm_stage_and_never_leaks_exception_text(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    secret = "EXTERNAL_EXCEPTION_SECRET_516 /home/owner/private/secret.txt"
    claim = _running_claim()
    store = _FakeStore(claim_result=claim, history=[("user", "synthetic")])
    provider = _ErrorProvider(LLMRateLimited(secret))
    owner = uuid4()
    worker = _worker(tmp_path, owner, store, provider)

    assert asyncio.run(worker.tick()) is True
    assert store.finished == [("chat.failed", None, "rate_limited")]

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    failed = terminal[0]
    assert failed.event == CHAT_TURN_FAILED_EVENT
    assert failed.outcome == "failed"
    assert failed.reason == "rate_limited"
    assert _SAFE_REASON.match(failed.reason or "")
    assert failed.level.value == "warning"
    fields = failed.fields
    assert _TERMINAL_FIELDS <= set(fields)
    assert fields["failure_stage"] == "llm"
    assert fields["reason"] == "rate_limited"
    assert fields["cancelled"] is False
    assert fields["outcome"] == "failed"
    assert fields["attempts"] >= 1

    serialized = _serialized(sink, stream)
    assert secret not in serialized
    assert "EXTERNAL_EXCEPTION_SECRET_516" not in serialized
    assert "secret.txt" not in serialized


def test_failed_tool_loop_limit_records_tool_stage_and_distinct_reason(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    claim = _running_claim()
    store = _FakeStore(claim_result=claim, history=[("user", "상태")])
    provider = MockLLMProvider(
        model="mock-text",
        deltas=(),
        tool_calls=(
            LLMToolCall(id="call-1", name="monitoring.status", arguments="{}"),
        ),
    )
    owner = uuid4()
    worker = _worker(
        tmp_path,
        owner,
        store,
        provider,
        max_model_steps=1,
    )

    assert asyncio.run(worker.tick()) is True
    assert store.finished == [
        ("chat.failed", None, "model_step_limit_exceeded")
    ]

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    failed = terminal[0]
    assert failed.event == CHAT_TURN_FAILED_EVENT
    assert failed.reason == "tool_loop_limit"
    fields = failed.fields
    assert fields["failure_stage"] == "tool"
    assert fields["reason"] == "tool_loop_limit"
    assert fields["attempts"] == 1
    assert fields["tool_calls"] == 0
    assert fields["cancelled"] is False


def test_failed_tool_error_records_tool_stage_and_safe_code(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    claim = _running_claim()
    store = _FakeStore(claim_result=claim, history=[("user", "상태")])
    error = ToolError("tool_unavailable", 503)
    error.args = ("EXTERNAL_TOOL_SECRET_516",)
    provider = _ErrorProvider(error)
    owner = uuid4()
    worker = _worker(tmp_path, owner, store, provider)

    assert asyncio.run(worker.tick()) is True
    assert store.finished == [("chat.failed", None, "tool_unavailable")]

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    failed = terminal[0]
    assert failed.reason == "tool_unavailable"
    assert failed.fields["failure_stage"] == "tool"
    assert failed.fields["reason"] == "tool_unavailable"
    assert failed.fields["cancelled"] is False
    assert "EXTERNAL_TOOL_SECRET_516" not in json.dumps(
        sink.dicts, ensure_ascii=False
    )


def test_failed_reply_parse_stage_records_safe_reason(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    claim = replace(_running_claim(), core_version=2)
    store = _FakeStore(claim_result=claim, history=[("user", "synthetic")])
    provider = MockLLMProvider(model="mock-text", deltas=("reply",))
    owner = uuid4()
    worker = _worker(tmp_path, owner, store, provider)

    assert asyncio.run(worker.tick()) is True
    assert store.finished == [("chat.failed", None, "reply_failed")]

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    failed = terminal[0]
    assert failed.event == CHAT_TURN_FAILED_EVENT
    assert failed.reason == "reply_failed"
    assert failed.fields["failure_stage"] == "reply_parse"
    assert failed.fields["reason"] == "reply_failed"
    assert failed.fields["cancelled"] is False


def test_failed_widget_stage_records_widget_stage(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink, _stream = capture

    async def broken_render_parts(
        self: ChatWorker,
        claim: Any,
        content: Any,
        *,
        prefix_text: str = "",
        extra_widgets: tuple[Any, ...] = (),
        lifecycle: Any = None,
    ) -> tuple[Any, ...]:
        del self, claim, content, prefix_text, extra_widgets, lifecycle
        raise WidgetRenderError("render_failed")

    monkeypatch.setattr(ChatWorker, "_render_parts", broken_render_parts)
    claim = _running_claim()
    store = _FakeStore(claim_result=claim, history=[("user", "synthetic")])
    provider = MockLLMProvider(model="mock-text", deltas=("reply",))
    owner = uuid4()
    worker = _worker(tmp_path, owner, store, provider)

    assert asyncio.run(worker.tick()) is True
    assert store.finished == [("chat.failed", None, "reply_failed")]

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    failed = terminal[0]
    assert failed.event == CHAT_TURN_FAILED_EVENT
    assert failed.reason == "render_failed"
    assert failed.fields["failure_stage"] == "widget"
    assert failed.fields["reason"] == "render_failed"
    assert failed.fields["cancelled"] is False


def test_failed_persist_stage_records_persist_stage(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    claim = _running_claim()
    store = _FailingFinishStore(claim_result=claim, history=[("user", "synthetic")])
    provider = MockLLMProvider(model="mock-text", deltas=("reply",))
    owner = uuid4()
    worker = _worker(tmp_path, owner, store, provider)

    with pytest.raises(ChatUnavailable):
        asyncio.run(worker.tick())

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    failed = terminal[0]
    assert failed.event == CHAT_TURN_FAILED_EVENT
    assert failed.reason == "unavailable"
    assert failed.fields["failure_stage"] == "persist"
    assert failed.fields["reason"] == "unavailable"
    assert failed.fields["cancelled"] is False
    assert failed.fields["persist_ms"] is not None
    assert failed.fields["persist_ms"] >= 0


def test_cancel_confirmation_failure_uses_distinct_reason_code(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    claim = _running_claim()
    store = _FailingRenewStore(
        claim_result=claim,
        history=[("user", "synthetic")],
    )
    owner = uuid4()
    worker = _worker(
        tmp_path,
        owner,
        store,
        _HangingProvider(),
        lease_renew_interval_seconds=0.005,
    )

    with pytest.raises(ChatUnavailable):
        asyncio.run(worker.tick())

    terminal = _terminal_events(sink)
    assert len(terminal) == 1
    failed = terminal[0]
    assert failed.event == CHAT_TURN_FAILED_EVENT
    assert failed.reason == "cancel_confirmation_failed"
    assert _SAFE_REASON.match(failed.reason or "")
    assert failed.fields["failure_stage"] == "persist"
    assert failed.fields["reason"] == "cancel_confirmation_failed"
    assert failed.fields["cancelled"] is False


def test_worker_reports_persisted_queue_wait_ms(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    claim = _running_claim()
    claim = replace(
        claim,
        turn=claim.turn.model_copy(
            update={
                "created_at": datetime.now(UTC) - timedelta(milliseconds=250)
            }
        ),
    )
    store = _FakeStore(claim_result=claim, history=[("user", "synthetic")])
    provider = MockLLMProvider(model="mock-text", deltas=("reply",))
    worker = _worker(tmp_path, uuid4(), store, provider)

    assert asyncio.run(worker.tick()) is True

    started = sink.find(event=CHAT_TURN_STARTED_EVENT)[0]
    assert started.fields["queue_wait_ms"] >= 200
    terminal = _terminal_events(sink)[0]
    assert terminal.fields["queue_wait_ms"] == started.fields["queue_wait_ms"]


def test_worker_lease_lost_emits_structured_safe_event(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    claim = _running_claim()
    store = _FailingFinishStore(claim_result=claim, history=[("user", "synthetic")])
    provider = MockLLMProvider(model="mock-text", deltas=("reply",))
    worker = _worker(tmp_path, uuid4(), store, provider)

    with pytest.raises(ChatUnavailable):
        asyncio.run(worker.tick())

    events = sink.find(event="chat.worker.lease_lost")
    assert len(events) == 1
    event = events[0]
    assert event.component == "chat"
    assert event.outcome == "failed"
    assert event.reason == "unavailable"
    assert event.fields["stage"] == "persist"
    assert event.fields["reason"] == "unavailable"
    assert event.trace is not None
    assert event.trace.get("turn_id") == str(claim.turn.id)


def test_worker_turn_metrics_use_bounded_enum_labels(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    reset_worker_turn_metrics()
    try:
        claim = _running_claim()
        store = _FakeStore(claim_result=claim, history=[("user", "synthetic")])
        provider = _ErrorProvider(LLMRateLimited("synthetic secret"))
        worker = _worker(tmp_path, uuid4(), store, provider)

        assert asyncio.run(worker.tick()) is True

        metrics = render_worker_turn_metrics()
        assert (
            'pda_worker_turns_total{outcome="failed",stage="llm"} 1'
            in metrics
        )
        assert (
            'pda_worker_turn_duration_seconds_count{outcome="failed",stage="llm"} 1'
            in metrics
        )
        assert (
            'pda_worker_turn_duration_seconds_sum{outcome="failed",stage="llm"}'
            in metrics
        )
        assert str(claim.turn.id) not in metrics
        assert str(claim.request_id) not in metrics
    finally:
        reset_worker_turn_metrics()
