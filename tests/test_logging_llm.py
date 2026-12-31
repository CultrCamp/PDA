"""LLM request monotonic metrics and safe structured logging (LOG-26, spec §11)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncGenerator, Iterator
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from pda_agent_runtime import provider_router
from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.provider_router import (
    LLM_REQUEST_CANCELLED,
    LLM_REQUEST_FAILED,
    LLM_REQUEST_FINISHED,
    LLM_REQUEST_FIRST_TOKEN,
    LLM_REQUEST_STARTED,
    PolicyLLMRouter,
    ProviderRoute,
    UsagePolicy,
    UsageRecord,
    compute_key_scope_hash,
)
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import FakeMonotonicClock, MemoryCaptureSink
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCaptureContext,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMRateLimited,
    LLMRequest,
    LLMRequestCancelled,
    LLMStreamRef,
    LLMTextDelta,
    LLMTimeout,
    LLMUsage,
)

_SENSITIVE_SYSTEM = "SENSITIVE_SYSTEM_PROMPT_523"
_SENSITIVE_PROMPT = "SENSITIVE_USER_PROMPT_523"
_SENSITIVE_RESPONSE = "SENSITIVE_MODEL_RESPONSE_523"
_SENSITIVE_ERROR = "SENSITIVE_EXTERNAL_ERROR_523"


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


class _FakeTime:
    def __init__(self, clock: FakeMonotonicClock) -> None:
        self.monotonic = clock


def _patch_clock(
    monkeypatch: pytest.MonkeyPatch, clock: FakeMonotonicClock
) -> None:
    monkeypatch.setattr(provider_router, "time", _FakeTime(clock))


type _Step = tuple[str, object]


class _ScriptedProvider:
    """Test double that advances the injected monotonic clock per step."""

    def __init__(
        self,
        *,
        model: str,
        clock: FakeMonotonicClock,
        scripts: list[list[_Step]],
    ) -> None:
        if not scripts:
            raise ValueError("At least one script is required")
        self._model = model
        self._clock = clock
        self._scripts = scripts
        self.calls = 0

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({self._model}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        script = self._scripts[min(self.calls, len(self._scripts) - 1)]
        self.calls += 1
        for kind, value in script:
            if kind == "advance":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise AssertionError("advance step requires a number")
                self._clock.advance_ms(float(value))
            elif kind == "text":
                if not isinstance(value, str):
                    raise AssertionError("text step requires a string")
                yield LLMTextDelta(request.request_id, value)
            elif kind == "complete":
                if not isinstance(value, LLMUsage):
                    raise AssertionError("complete step requires LLMUsage")
                yield LLMCompleted(request.request_id, usage=value)
            elif kind == "raise":
                if not isinstance(value, BaseException):
                    raise AssertionError("raise step requires an exception")
                raise value
            else:
                raise AssertionError(f"unknown step kind: {kind}")

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


@dataclass
class _RouteSpec:
    provider_key: str
    model: str
    provider: _ScriptedProvider
    provider_id: UUID = field(default_factory=uuid4)
    policy: UsagePolicy = field(default_factory=UsagePolicy)


def _build_router(
    tmp_path: Path,
    specs: list[_RouteSpec],
    *,
    allow_fallback: bool = False,
    records: list[UsageRecord] | None = None,
    usage_totals: dict[UUID, float] | None = None,
    rate_limit_retry_delays: tuple[float, ...] = (0.0,),
) -> PolicyLLMRouter:
    routes: list[ProviderRoute] = []
    for spec in specs:
        slot_store = LLMSlotStore.initialize(
            tmp_path / spec.provider_key, subscription_id=spec.provider_id
        )
        gateway = LLMGateway(
            spec.provider,
            slot_store=slot_store,
            timeout_seconds=5,
        )
        routes.append(
            ProviderRoute(
                provider_id=spec.provider_id,
                provider_key=spec.provider_key,
                model=spec.model,
                key_scope_hash=compute_key_scope_hash(
                    f"https://{spec.provider_key}.example.test/v1",
                    f"key-{spec.provider_key}",
                ),
                gateway=gateway,
                policy=spec.policy,
            )
        )
    usage_reader = (
        (lambda provider_id, _policy: usage_totals.get(provider_id, 0.0))
        if usage_totals is not None
        else None
    )
    return PolicyLLMRouter(
        routes,
        allow_fallback=allow_fallback,
        usage_reader=usage_reader,
        usage_recorder=records.append if records is not None else None,
        rate_limit_retry_delays=rate_limit_retry_delays,
    )


def _request(model: str) -> LLMRequest:
    return LLMRequest(
        uuid4(),
        model,
        (
            LLMMessage("system", _SENSITIVE_SYSTEM),
            LLMMessage("user", _SENSITIVE_PROMPT),
        ),
    )


def _serialized_events(sink: MemoryCaptureSink) -> str:
    return json.dumps([event.to_dict() for event in sink.events], ensure_ascii=False)


def _assert_sensitive_text_absent(
    sink: MemoryCaptureSink, stream: io.StringIO
) -> None:
    serialized = _serialized_events(sink)
    console = stream.getvalue()
    for sensitive in (
        _SENSITIVE_SYSTEM,
        _SENSITIVE_PROMPT,
        _SENSITIVE_RESPONSE,
        _SENSITIVE_ERROR,
    ):
        assert sensitive not in serialized
        assert sensitive not in console


def test_llm_request_success_records_monotonic_metrics_matching_ledger(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sink, stream = capture
    clock = FakeMonotonicClock(1000.0)
    _patch_clock(monkeypatch, clock)
    usage = LLMUsage(
        prompt_tokens=10,
        completion_tokens=20,
        total_tokens=30,
        measured=True,
    )
    provider = _ScriptedProvider(
        model="m-chat",
        clock=clock,
        scripts=[
            [
                ("advance", 120),
                ("text", _SENSITIVE_RESPONSE),
                ("advance", 80),
                ("text", " more"),
                ("advance", 300),
                ("complete", usage),
            ]
        ],
    )
    records: list[UsageRecord] = []
    router = _build_router(
        tmp_path,
        [_RouteSpec("primary", "m-chat", provider)],
        records=records,
    )

    request = _request("m-chat")

    async def exercise() -> list[LLMEvent]:
        return [event async for event in router.stream(request)]

    events = asyncio.run(exercise())
    assert [type(event).__name__ for event in events] == [
        "LLMTextDelta",
        "LLMTextDelta",
        "LLMCompleted",
    ]

    started = sink.find(event=LLM_REQUEST_STARTED)
    first_token = sink.find(event=LLM_REQUEST_FIRST_TOKEN)
    finished = sink.find(event=LLM_REQUEST_FINISHED)
    assert len(started) == 1
    assert len(first_token) == 1
    assert len(finished) == 1
    assert sink.find(event=LLM_REQUEST_FAILED) == []
    assert sink.find(event=LLM_REQUEST_CANCELLED) == []

    start_fields = started[0].fields
    assert started[0].component == "provider"
    assert start_fields["request_id"] == str(request.request_id)
    assert start_fields["provider_key"] == "primary"
    assert start_fields["model"] == "m-chat"
    assert start_fields["attempt"] == 1
    assert start_fields["retry_index"] == 0
    assert start_fields["request_kind"] == "chat"
    assert start_fields["fallback_used"] is False
    assert start_fields["fallback_reason"] is None
    assert start_fields["duration_ms"] == 0

    token_fields = first_token[0].fields
    assert token_fields["ttft_ms"] == 120
    assert token_fields["first_visible_ms"] == 120
    assert token_fields["duration_ms"] == 120

    assert len(records) == 1
    record = records[0]
    assert record.outcome == "succeeded"
    finished_event = finished[0]
    finished_fields = finished_event.fields
    assert finished_event.outcome == "ok"
    assert finished_event.reason is None
    assert finished_event.duration_ms == 500
    assert finished_fields["duration_ms"] == 500
    assert finished_fields["ttft_ms"] == record.ttft_ms == 120
    assert finished_fields["first_visible_ms"] == 120
    assert finished_fields["input_tokens"] == record.prompt_tokens == 10
    assert finished_fields["output_tokens"] == record.completion_tokens == 20
    assert finished_fields["reasoning_tokens"] == 0
    assert finished_fields["tps"] == pytest.approx(40.0)
    assert finished_fields["attempt"] == 1
    assert finished_fields["retry_index"] == 0
    assert finished_fields["request_kind"] == "chat"
    assert finished_fields["fallback_used"] is False
    assert finished_fields["fallback_reason"] is None
    assert finished_fields["request_id"] == str(request.request_id)

    _assert_sensitive_text_absent(sink, stream)


def test_streaming_partial_failure_is_failed_never_finished_or_ok(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sink, stream = capture
    clock = FakeMonotonicClock(2000.0)
    _patch_clock(monkeypatch, clock)
    provider = _ScriptedProvider(
        model="m-partial",
        clock=clock,
        scripts=[
            [
                ("advance", 100),
                ("text", _SENSITIVE_RESPONSE),
                ("advance", 250),
                ("raise", LLMTimeout(_SENSITIVE_ERROR)),
            ]
        ],
    )
    records: list[UsageRecord] = []
    router = _build_router(
        tmp_path,
        [_RouteSpec("primary", "m-partial", provider)],
        records=records,
    )

    async def exercise() -> list[LLMEvent]:
        received: list[LLMEvent] = []
        with pytest.raises(LLMTimeout):
            async for event in router.stream(_request("m-partial")):
                received.append(event)
        return received

    received = asyncio.run(exercise())
    assert [type(event).__name__ for event in received] == ["LLMTextDelta"]

    assert len(sink.find(event=LLM_REQUEST_STARTED)) == 1
    assert len(sink.find(event=LLM_REQUEST_FIRST_TOKEN)) == 1
    assert sink.find(event=LLM_REQUEST_FINISHED) == []
    failed = sink.find(event=LLM_REQUEST_FAILED)
    assert len(failed) == 1
    assert failed[0].outcome == "failed"
    assert failed[0].reason == "timeout"
    assert failed[0].duration_ms == 350
    fields = failed[0].fields
    assert fields["reason"] == "timeout"
    assert fields["ttft_ms"] == 100
    assert fields["first_visible_ms"] == 100
    assert fields["duration_ms"] == 350
    assert fields["attempt"] == 1
    assert fields["retry_index"] == 0
    assert fields["request_kind"] == "chat"
    assert fields["fallback_used"] is False

    assert len(records) == 1
    record = records[0]
    assert record.outcome == "timeout"
    assert fields["input_tokens"] == record.prompt_tokens
    assert fields["output_tokens"] == record.completion_tokens
    assert fields["output_tokens"] > 0
    assert fields["reasoning_tokens"] == 0
    assert fields["tps"] == pytest.approx(
        fields["output_tokens"] / (350 / 1000.0)
    )

    _assert_sensitive_text_absent(sink, stream)


def test_cancelled_llm_request_emits_cancelled_not_finished(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sink, stream = capture
    clock = FakeMonotonicClock(3000.0)
    _patch_clock(monkeypatch, clock)
    provider = _ScriptedProvider(
        model="m-cancel",
        clock=clock,
        scripts=[
            [
                ("advance", 40),
                ("text", _SENSITIVE_RESPONSE),
                ("advance", 60),
                ("raise", LLMRequestCancelled(_SENSITIVE_ERROR)),
            ],
            [
                ("advance", 50),
                ("text", "partial"),
                ("advance", 500),
                ("complete", LLMUsage(prompt_tokens=1, completion_tokens=1)),
            ],
        ],
    )
    router = _build_router(
        tmp_path,
        [_RouteSpec("primary", "m-cancel", provider)],
    )

    async def exercise() -> None:
        with pytest.raises(LLMRequestCancelled):
            async for _ in router.stream(_request("m-cancel")):
                pass
        # Consumer cancellation (early close) also records a cancelled attempt.
        async with aclosing(router.stream(_request("m-cancel"))) as events:
            first = await anext(events)
            assert isinstance(first, LLMTextDelta)

    asyncio.run(exercise())
    cancelled = sink.find(event=LLM_REQUEST_CANCELLED)
    assert len(cancelled) == 2
    assert sink.find(event=LLM_REQUEST_FINISHED) == []
    assert sink.find(event=LLM_REQUEST_FAILED) == []
    for event in cancelled:
        assert event.outcome == "cancelled"
        assert event.reason == "cancelled"
        assert event.fields["reason"] == "cancelled"
        assert event.fields["ttft_ms"] is not None
        assert event.fields["first_visible_ms"] is not None
        assert event.fields["duration_ms"] > 0
        assert event.fields["output_tokens"] > 0
    assert cancelled[0].fields["duration_ms"] == 100
    assert cancelled[1].fields["duration_ms"] == 50

    _assert_sensitive_text_absent(sink, stream)


def test_rate_limit_retry_records_attempt_and_retry_index(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(4000.0)
    _patch_clock(monkeypatch, clock)
    provider = _ScriptedProvider(
        model="m-retry",
        clock=clock,
        scripts=[
            [("advance", 20), ("raise", LLMRateLimited(_SENSITIVE_ERROR))],
            [
                ("advance", 30),
                ("text", "recovered"),
                ("advance", 70),
                ("complete", LLMUsage(prompt_tokens=5, completion_tokens=7)),
            ],
        ],
    )
    records: list[UsageRecord] = []
    router = _build_router(
        tmp_path,
        [_RouteSpec("primary", "m-retry", provider)],
        records=records,
        rate_limit_retry_delays=(0.0,),
    )

    async def exercise() -> None:
        events = [
            event
            async for event in router.stream(
                _request("m-retry"), request_kind="preflight"
            )
        ]
        assert isinstance(events[-1], LLMCompleted)

    asyncio.run(exercise())
    assert [record.outcome for record in records] == ["rate_limited", "succeeded"]

    started = sink.find(event=LLM_REQUEST_STARTED)
    failed = sink.find(event=LLM_REQUEST_FAILED)
    finished = sink.find(event=LLM_REQUEST_FINISHED)
    assert len(started) == 2
    assert len(failed) == 1
    assert len(finished) == 1

    assert failed[0].outcome == "failed"
    assert failed[0].reason == "rate_limited"
    assert failed[0].fields["attempt"] == 1
    assert failed[0].fields["retry_index"] == 0
    assert failed[0].fields["request_kind"] == "preflight"
    assert failed[0].fields["fallback_used"] is False
    assert failed[0].fields["duration_ms"] == 20

    assert finished[0].fields["attempt"] == 2
    assert finished[0].fields["retry_index"] == 1
    assert finished[0].fields["request_kind"] == "preflight"
    assert finished[0].fields["fallback_used"] is False
    assert finished[0].fields["ttft_ms"] == 30
    assert finished[0].fields["first_visible_ms"] == 30
    assert finished[0].fields["duration_ms"] == 100
    assert finished[0].fields["tps"] == pytest.approx(70.0)
    assert started[1].fields["attempt"] == 2
    assert started[1].fields["retry_index"] == 1


def test_fallback_marks_fallback_used_and_infers_specialist_request_kind(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(5000.0)
    _patch_clock(monkeypatch, clock)
    primary_provider = _ScriptedProvider(
        model="m-primary",
        clock=clock,
        scripts=[
            [("advance", 10), ("raise", LLMRateLimited(_SENSITIVE_ERROR))]
        ],
    )
    fallback_provider = _ScriptedProvider(
        model="m-fallback",
        clock=clock,
        scripts=[
            [
                ("advance", 25),
                ("text", "fallback"),
                ("advance", 75),
                ("complete", LLMUsage(prompt_tokens=3, completion_tokens=4)),
            ]
        ],
    )
    records: list[UsageRecord] = []
    router = _build_router(
        tmp_path,
        [
            _RouteSpec("primary", "m-primary", primary_provider),
            _RouteSpec("fallback", "m-fallback", fallback_provider),
        ],
        allow_fallback=True,
        records=records,
        rate_limit_retry_delays=(),
    )
    capture_context = LLMCaptureContext(
        stream=LLMStreamRef("agentic_task_run", uuid4(), uuid4()),
        trace_id=uuid4(),
        turn_id=uuid4(),
        core_prompt_version=1,
        prompt_hash="synthetic-hash",
    )
    request = LLMRequest(
        uuid4(),
        "m-primary",
        (LLMMessage("user", _SENSITIVE_PROMPT),),
        capture=capture_context,
    )

    async def exercise() -> None:
        events = [event async for event in router.stream(request)]
        assert isinstance(events[-1], LLMCompleted)

    asyncio.run(exercise())
    assert [record.outcome for record in records] == ["rate_limited", "succeeded"]

    failed = sink.find(event=LLM_REQUEST_FAILED)
    finished = sink.find(event=LLM_REQUEST_FINISHED)
    assert len(failed) == 1
    assert len(finished) == 1
    assert failed[0].fields["provider_key"] == "primary"
    assert failed[0].fields["model"] == "m-primary"
    assert failed[0].fields["fallback_used"] is False
    assert failed[0].fields["fallback_reason"] is None
    assert failed[0].fields["request_id"] == str(request.request_id)
    assert failed[0].fields["request_kind"] == "specialist"
    assert failed[0].fields["attempt"] == 1

    assert finished[0].fields["provider_key"] == "fallback"
    assert finished[0].fields["model"] == "m-fallback"
    assert finished[0].fields["fallback_used"] is True
    assert finished[0].fields["fallback_reason"] == "rate_limited"
    assert finished[0].fields["request_id"] == str(request.request_id)
    assert finished[0].fields["request_kind"] == "specialist"
    assert finished[0].fields["attempt"] == 2
    assert finished[0].fields["retry_index"] == 0
    assert finished[0].fields["duration_ms"] == 100
    assert finished[0].fields["tps"] == pytest.approx(40.0)
    # Token/cost metrics stay per-attempt (no double counting across fallback).
    assert len(records) == 2
    assert records[1].prompt_tokens == 3
    assert records[1].completion_tokens == 4
    assert records[1].total_tokens == 7


def test_quota_block_emits_safe_failed_reason_without_raw_provider_text(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sink, stream = capture
    clock = FakeMonotonicClock(6000.0)
    _patch_clock(monkeypatch, clock)
    primary_provider = _ScriptedProvider(
        model="m-primary",
        clock=clock,
        scripts=[[("complete", LLMUsage(prompt_tokens=1, completion_tokens=1))]],
    )
    fallback_provider = _ScriptedProvider(
        model="m-fallback",
        clock=clock,
        scripts=[
            [
                ("advance", 10),
                ("text", "ok"),
                ("advance", 90),
                ("complete", LLMUsage(prompt_tokens=2, completion_tokens=3)),
            ]
        ],
    )
    primary_spec = _RouteSpec(
        "primary",
        "m-primary",
        primary_provider,
        policy=UsagePolicy(mode="hard", metric="requests", threshold=1),
    )
    fallback_spec = _RouteSpec("fallback", "m-fallback", fallback_provider)
    records: list[UsageRecord] = []
    router = _build_router(
        tmp_path,
        [primary_spec, fallback_spec],
        allow_fallback=True,
        records=records,
        usage_totals={primary_spec.provider_id: 5.0, fallback_spec.provider_id: 0.0},
        rate_limit_retry_delays=(),
    )

    async def exercise() -> None:
        events = [event async for event in router.stream(_request("m-primary"))]
        assert isinstance(events[-1], LLMCompleted)

    asyncio.run(exercise())
    assert [record.outcome for record in records] == ["quota_blocked", "succeeded"]
    failed = sink.find(event=LLM_REQUEST_FAILED)
    finished = sink.find(event=LLM_REQUEST_FINISHED)
    assert len(failed) == 1
    assert failed[0].outcome == "failed"
    assert failed[0].reason == "quota_exceeded"
    assert failed[0].fields["provider_key"] == "primary"
    assert failed[0].fields["fallback_used"] is False
    assert failed[0].fields["attempt"] == 1
    assert len(finished) == 1
    assert finished[0].fields["fallback_used"] is True
    assert finished[0].fields["fallback_reason"] == "quota_exceeded"
    assert finished[0].fields["attempt"] == 2
    assert failed[0].fields["fallback_reason"] is None

    _assert_sensitive_text_absent(sink, stream)
