"""Gateway slot history logging tests (LOG-27, spec §11).

Slot events are transition history only: the durable slot store remains the
single authority for ownership. These tests verify the structured event
contract, trace/job correlation, cancellation distinction, and that logging
failures never alter slot ownership or confirm remote termination.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
from collections.abc import AsyncGenerator, Iterator
from contextlib import aclosing
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import (
    SLOT_ACQUIRE_EVENT,
    SLOT_CANCEL_CONFIRMED_EVENT,
    SLOT_CANCEL_REQUESTED_EVENT,
    SLOT_CANCEL_RESULT_EVENT,
    SLOT_MARK_UNKNOWN_EVENT,
    SLOT_OPERATOR_RELEASE_EVENT,
    SLOT_RELEASE_EVENT,
    SLOT_TERMINATION_CONFIRMED_EVENT,
    SLOT_WAIT_EVENT,
    LLMSlotStore,
)
from pda_logging import (
    EventEnvelope,
    LoggingRuntimeConfig,
    configure_logging,
    shutdown_logging,
)
from pda_logging.context import clear_trace
from pda_logging.testing import (
    MemoryCaptureSink,
    isolated_trace_context,
    make_trace,
)
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMRequest,
    LLMTextDelta,
    LLMTimeout,
)

_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class _HangingProvider:
    """Provider whose remote stream stays active until explicitly released."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.remote_active: set[UUID] = set()
        self.cancel_confirmed = False
        self.cancel_calls: list[UUID] = []

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({"test-model"}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.remote_active.add(request.request_id)
        self.started.set()
        yield LLMTextDelta(request.request_id, "partial")
        await self.release.wait()
        self.remote_active.discard(request.request_id)
        yield LLMCompleted(request.request_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        self.cancel_calls.append(request_id)
        if self.cancel_confirmed and request_id in self.remote_active:
            self.remote_active.discard(request_id)
            return CancelResult.CONFIRMED
        return CancelResult.UNCONFIRMED


class _FailingSink:
    """Sink that always fails to exercise logging failure isolation."""

    def __init__(self) -> None:
        self.calls = 0

    def write(self, envelope: object) -> None:
        del envelope
        self.calls += 1
        raise RuntimeError("synthetic logging sink failure")


def _make_request(model: str = "test-model") -> LLMRequest:
    return LLMRequest(uuid4(), model, (LLMMessage("user", "synthetic prompt"),))


async def _collect(gateway: LLMGateway, request: LLMRequest) -> list[LLMEvent]:
    return [event async for event in gateway.stream(request)]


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


def _assert_slot_event(
    event: EventEnvelope,
    *,
    event_name: str,
    request_id: UUID,
    owner_epoch: int,
    trace_id: str,
    job_id: str,
    previous_state: str | None = None,
    new_state: str | None = None,
) -> None:
    assert event.event == event_name
    assert event.component == "gateway"
    trace = event.trace
    assert trace is not None
    assert trace.get("trace_id") == trace_id
    assert trace.get("job_id") == job_id
    fields = event.fields
    assert set(fields) == {
        "request_id",
        "owner_epoch",
        "reason",
        "duration_ms",
        "previous_state",
        "new_state",
        "occupancy_ms",
    }
    assert fields["request_id"] == str(request_id)
    assert fields["owner_epoch"] == owner_epoch
    assert isinstance(fields["owner_epoch"], int)
    assert isinstance(fields["reason"], str)
    assert _SAFE_CODE.match(fields["reason"])
    assert fields["reason"] == event.reason
    assert isinstance(fields["duration_ms"], int)
    assert fields["duration_ms"] >= 0
    assert fields["duration_ms"] == event.duration_ms
    assert fields["previous_state"] in {"idle", "active", "unknown"}
    assert fields["new_state"] in {"idle", "active", "unknown"}
    if previous_state is not None:
        assert fields["previous_state"] == previous_state
    if new_state is not None:
        assert fields["new_state"] == new_state
    assert isinstance(fields["occupancy_ms"], int)
    assert fields["occupancy_ms"] >= 0


def test_acquire_and_release_events_include_fields_and_trace(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def run() -> None:
        slot_store = LLMSlotStore.initialize(
            tmp_path / "slot", subscription_id=uuid4()
        )
        provider = _HangingProvider()
        provider.release.set()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=2)
        request = _make_request()
        with isolated_trace_context(
            make_trace(trace_id="trace-gw-acquire", job_id="job-gw-acquire")
        ):
            events = await _collect(gateway, request)

        assert isinstance(events[-1], LLMCompleted)
        slot_events = [
            event
            for event in sink.events
            if event.event in {SLOT_ACQUIRE_EVENT, SLOT_RELEASE_EVENT}
        ]
        assert [event.event for event in slot_events] == [
            SLOT_ACQUIRE_EVENT,
            SLOT_RELEASE_EVENT,
        ]
        acquire, release = slot_events
        _assert_slot_event(
            acquire,
            event_name=SLOT_ACQUIRE_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-acquire",
            job_id="job-gw-acquire",
            previous_state="idle",
            new_state="active",
        )
        assert acquire.fields["reason"] == "slot_claimed"
        assert acquire.fields["occupancy_ms"] == 0
        _assert_slot_event(
            release,
            event_name=SLOT_RELEASE_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-acquire",
            job_id="job-gw-acquire",
            previous_state="active",
            new_state="idle",
        )
        assert release.fields["reason"] == "completed"
        assert gateway.slot_state().lifecycle_state == "idle"

    asyncio.run(run())


def test_wait_event_records_slot_contention_and_trace(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def run() -> None:
        slot_store = LLMSlotStore.initialize(
            tmp_path / "slot", subscription_id=uuid4()
        )
        blocker = _make_request()
        with slot_store.locked() as slot:
            assert slot is not None
            assert slot.claim(blocker.request_id) == 1
        gateway = LLMGateway(
            _HangingProvider(), slot_store=slot_store, timeout_seconds=2
        )
        request = _make_request()
        with (
            isolated_trace_context(
                make_trace(trace_id="trace-gw-wait", job_id="job-gw-wait")
            ),
            pytest.raises(LLMGatewayBusy),
        ):
            await _collect(gateway, request)

        wait_events = sink.find(event=SLOT_WAIT_EVENT)
        assert len(wait_events) == 1
        wait = wait_events[0]
        _assert_slot_event(
            wait,
            event_name=SLOT_WAIT_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-wait",
            job_id="job-gw-wait",
            previous_state="active",
            new_state="active",
        )
        assert wait.fields["reason"] == "slot_not_idle"
        assert slot_store.state().request_id == blocker.request_id
        assert slot_store.state().lifecycle_state == "active"

    asyncio.run(run())


def test_timeout_mark_unknown_and_confirmed_termination_events(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def run() -> None:
        slot_store = LLMSlotStore.initialize(
            tmp_path / "slot", subscription_id=uuid4()
        )
        provider = _HangingProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=0.05)
        request = _make_request()
        with isolated_trace_context(
            make_trace(trace_id="trace-gw-unknown", job_id="job-gw-unknown")
        ):
            async with aclosing(gateway.stream(request)) as stream:
                assert await anext(stream) == LLMTextDelta(
                    request.request_id, "partial"
                )
                with pytest.raises(LLMTimeout):
                    await anext(stream)

            state = gateway.slot_state()
            assert state.lifecycle_state == "unknown"
            assert state.request_id == request.request_id
            assert state.owner_epoch == 1
            assert gateway.active_request_id == request.request_id

            # Unconfirmed remote cancellation must not log or act as confirmation.
            assert (
                await gateway.confirm_termination(request.request_id)
                is CancelResult.UNCONFIRMED
            )
            assert sink.find(event=SLOT_CANCEL_CONFIRMED_EVENT) == []
            assert sink.find(event=SLOT_RELEASE_EVENT) == []
            assert gateway.active_request_id == request.request_id

            provider.cancel_confirmed = True
            assert (
                await gateway.confirm_termination(request.request_id)
                is CancelResult.CONFIRMED
            )
            assert gateway.active_request_id is None
            assert gateway.slot_state().lifecycle_state == "idle"

        gateway_events = sink.find(component="gateway")
        event_names = [event.event for event in gateway_events]
        assert event_names == [
            SLOT_ACQUIRE_EVENT,
            SLOT_MARK_UNKNOWN_EVENT,
            SLOT_CANCEL_CONFIRMED_EVENT,
            SLOT_TERMINATION_CONFIRMED_EVENT,
            SLOT_RELEASE_EVENT,
        ]
        by_name = {event.event: event for event in gateway_events}
        _assert_slot_event(
            by_name[SLOT_MARK_UNKNOWN_EVENT],
            event_name=SLOT_MARK_UNKNOWN_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-unknown",
            job_id="job-gw-unknown",
            previous_state="active",
            new_state="unknown",
        )
        assert by_name[SLOT_MARK_UNKNOWN_EVENT].fields["reason"] == "timeout"
        _assert_slot_event(
            by_name[SLOT_CANCEL_CONFIRMED_EVENT],
            event_name=SLOT_CANCEL_CONFIRMED_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-unknown",
            job_id="job-gw-unknown",
            previous_state="unknown",
            new_state="unknown",
        )
        assert (
            by_name[SLOT_CANCEL_CONFIRMED_EVENT].fields["reason"]
            == "remote_cancel_confirmed"
        )
        _assert_slot_event(
            by_name[SLOT_TERMINATION_CONFIRMED_EVENT],
            event_name=SLOT_TERMINATION_CONFIRMED_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-unknown",
            job_id="job-gw-unknown",
            previous_state="unknown",
            new_state="unknown",
        )
        assert (
            by_name[SLOT_TERMINATION_CONFIRMED_EVENT].fields["reason"]
            == "termination_confirmed"
        )
        _assert_slot_event(
            by_name[SLOT_RELEASE_EVENT],
            event_name=SLOT_RELEASE_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-unknown",
            job_id="job-gw-unknown",
            previous_state="unknown",
            new_state="idle",
        )
        assert by_name[SLOT_RELEASE_EVENT].fields["reason"] == "termination_confirmed"
        assert (
            by_name[SLOT_RELEASE_EVENT].fields["occupancy_ms"]
            >= by_name[SLOT_MARK_UNKNOWN_EVENT].fields["occupancy_ms"]
        )

    asyncio.run(run())


def test_cancel_requested_is_distinct_from_cancel_confirmed(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def run() -> None:
        slot_store = LLMSlotStore.initialize(
            tmp_path / "slot", subscription_id=uuid4()
        )
        provider = _HangingProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=2)
        request = _make_request()
        with isolated_trace_context(
            make_trace(trace_id="trace-gw-cancel", job_id="job-gw-cancel")
        ):
            async with aclosing(gateway.stream(request)) as stream:
                assert await anext(stream) == LLMTextDelta(
                    request.request_id, "partial"
                )
                assert (
                    await gateway.cancel_active(uuid4()) is CancelResult.UNCONFIRMED
                )
                assert sink.find(event=SLOT_CANCEL_REQUESTED_EVENT) == []

                assert (
                    await gateway.cancel_active(request.request_id)
                    is CancelResult.UNCONFIRMED
                )
                requested = sink.find(event=SLOT_CANCEL_REQUESTED_EVENT)
                assert len(requested) == 1
                assert sink.find(event=SLOT_CANCEL_CONFIRMED_EVENT) == []
                results = sink.find(event=SLOT_CANCEL_RESULT_EVENT)
                assert len(results) == 1
                assert results[0].outcome == "unconfirmed"
                assert gateway.active_request_id == request.request_id

                provider.cancel_confirmed = True
                assert (
                    await gateway.cancel_active(request.request_id)
                    is CancelResult.CONFIRMED
                )
                assert len(sink.find(event=SLOT_CANCEL_REQUESTED_EVENT)) == 2
                results = sink.find(event=SLOT_CANCEL_RESULT_EVENT)
                assert len(results) == 2
                assert [event.outcome for event in results] == [
                    "unconfirmed",
                    "confirmed",
                ]
                confirmed = sink.find(event=SLOT_CANCEL_CONFIRMED_EVENT)
                assert len(confirmed) == 1
                # Remote confirmation does not release the local slot by itself.
                assert gateway.active_request_id == request.request_id

                provider.release.set()
                assert isinstance(await anext(stream), LLMCompleted)

        assert gateway.active_request_id is None
        for event in sink.find(event=SLOT_CANCEL_REQUESTED_EVENT):
            _assert_slot_event(
                event,
                event_name=SLOT_CANCEL_REQUESTED_EVENT,
                request_id=request.request_id,
                owner_epoch=1,
                trace_id="trace-gw-cancel",
                job_id="job-gw-cancel",
                previous_state="active",
                new_state="active",
            )
            assert event.fields["reason"] == "local_cancel_requested"
        for event in sink.find(event=SLOT_CANCEL_RESULT_EVENT):
            _assert_slot_event(
                event,
                event_name=SLOT_CANCEL_RESULT_EVENT,
                request_id=request.request_id,
                owner_epoch=1,
                trace_id="trace-gw-cancel",
                job_id="job-gw-cancel",
                previous_state="active",
                new_state="active",
            )
        _assert_slot_event(
            confirmed[0],
            event_name=SLOT_CANCEL_CONFIRMED_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-cancel",
            job_id="job-gw-cancel",
            previous_state="active",
            new_state="active",
        )
        assert confirmed[0].fields["reason"] == "remote_cancel_confirmed"

    asyncio.run(run())


def test_operator_release_event_uses_safe_reason_and_trace(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture

    async def run() -> None:
        slot_store = LLMSlotStore.initialize(
            tmp_path / "slot", subscription_id=uuid4()
        )
        provider = _HangingProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=0.05)
        request = _make_request()
        raw_reason = "operator verified remote request ended"
        with isolated_trace_context(
            make_trace(trace_id="trace-gw-operator", job_id="job-gw-operator")
        ):
            async with aclosing(gateway.stream(request)) as events:
                assert await anext(events) == LLMTextDelta(
                    request.request_id, "partial"
                )
                with pytest.raises(LLMTimeout):
                    await anext(events)

            released = gateway.operator_release(
                request.request_id,
                expected_epoch=1,
                reason=raw_reason,
            )

        assert released.lifecycle_state == "idle"
        assert released.owner_epoch == 2
        operator_events = sink.find(event=SLOT_OPERATOR_RELEASE_EVENT)
        assert len(operator_events) == 1
        _assert_slot_event(
            operator_events[0],
            event_name=SLOT_OPERATOR_RELEASE_EVENT,
            request_id=request.request_id,
            owner_epoch=1,
            trace_id="trace-gw-operator",
            job_id="job-gw-operator",
            previous_state="unknown",
            new_state="idle",
        )
        assert operator_events[0].fields["reason"] == "operator_release"
        mark_event = sink.find(event=SLOT_MARK_UNKNOWN_EVENT)[0]
        assert (
            operator_events[0].fields["occupancy_ms"]
            >= mark_event.fields["occupancy_ms"]
        )
        captured = json.dumps(sink.dicts, ensure_ascii=False)
        assert raw_reason not in captured
        assert raw_reason not in stream.getvalue()

    asyncio.run(run())


def test_inspect_process_death_emits_mark_unknown_with_trace(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture
    slot_store = LLMSlotStore.initialize(tmp_path / "slot", subscription_id=uuid4())
    orphaned = _make_request()
    with slot_store.locked() as slot:
        assert slot is not None
        assert slot.claim(orphaned.request_id) == 1

    with isolated_trace_context(
        make_trace(trace_id="trace-gw-inspect", job_id="job-gw-inspect")
    ):
        inspected = slot_store.inspect()

    assert inspected.lifecycle_state == "unknown"
    assert inspected.unknown_reason == "owner_process_dead"
    mark_events = sink.find(event=SLOT_MARK_UNKNOWN_EVENT)
    assert len(mark_events) == 1
    _assert_slot_event(
        mark_events[0],
        event_name=SLOT_MARK_UNKNOWN_EVENT,
        request_id=orphaned.request_id,
        owner_epoch=1,
        trace_id="trace-gw-inspect",
        job_id="job-gw-inspect",
        previous_state="active",
        new_state="unknown",
    )
    assert mark_events[0].fields["reason"] == "owner_process_dead"


def test_logging_sink_failure_never_changes_authoritative_slot_state(
    tmp_path: Path,
) -> None:
    stream = io.StringIO()
    capture_sink = MemoryCaptureSink()
    failing_sink = _FailingSink()
    runtime = configure_logging(
        LoggingRuntimeConfig(
            level="debug",
            stream=stream,
            extra_sinks=(failing_sink, capture_sink),
        )
    )

    async def run() -> None:
        slot_store = LLMSlotStore.initialize(
            tmp_path / "slot", subscription_id=uuid4()
        )
        provider = _HangingProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=0.05)
        request = _make_request()
        with isolated_trace_context(
            make_trace(trace_id="trace-gw-fail", job_id="job-gw-fail")
        ):
            async with aclosing(gateway.stream(request)) as events:
                assert await anext(events) == LLMTextDelta(
                    request.request_id, "partial"
                )
                with pytest.raises(LLMTimeout):
                    await anext(events)

            state = gateway.slot_state()
            assert state.lifecycle_state == "unknown"
            assert state.request_id == request.request_id
            assert state.owner_epoch == 1
            assert gateway.active_request_id == request.request_id

            # A failed sink must not be read as remote termination confirmation.
            assert (
                await gateway.confirm_termination(request.request_id)
                is CancelResult.UNCONFIRMED
            )
            assert capture_sink.find(event=SLOT_CANCEL_CONFIRMED_EVENT) == []
            assert capture_sink.find(event=SLOT_RELEASE_EVENT) == []
            state = gateway.slot_state()
            assert state.lifecycle_state == "unknown"
            assert state.request_id == request.request_id
            assert gateway.active_request_id == request.request_id

            # Authoritative provider confirmation releases the slot regardless of logs.
            provider.cancel_confirmed = True
            assert (
                await gateway.confirm_termination(request.request_id)
                is CancelResult.CONFIRMED
            )
            assert gateway.active_request_id is None
            assert gateway.slot_state().lifecycle_state == "idle"

    asyncio.run(run())

    assert failing_sink.calls > 0
    assert runtime.failure_count > 0
    assert "logging_sink_failed" in stream.getvalue()
    # Failure isolation is per sink: other sinks still receive the events.
    assert capture_sink.find(event=SLOT_MARK_UNKNOWN_EVENT)
    assert len(capture_sink.find(event=SLOT_CANCEL_CONFIRMED_EVENT)) == 1
    assert len(capture_sink.find(event=SLOT_RELEASE_EVENT)) == 1
