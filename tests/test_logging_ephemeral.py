"""Ephemeral conversation logging privacy and minimal event tests (LOG-34)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from pda_attachments import ParsedAttachment
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.content import (
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentCategory,
)
from pda_logging.context import clear_trace, trace_scope
from pda_logging.testing import MemoryCaptureSink, make_trace
from pda_persistence.chat import ActiveSnapshot
from pda_persistence.ephemeral import (
    EPHEMERAL_CLEANUP_FAILED,
    EPHEMERAL_CLEANUP_FINISHED,
    EPHEMERAL_LOG_COMPONENT,
    EPHEMERAL_SESSION_ENTERED,
    EPHEMERAL_SESSION_EXITED,
    EphemeralConversationStore,
)

_ALLOWED_FIELD_KEYS = {"reason", "active_count", "purged_count", "duration_ms"}
_LONG_TERM_TRACE_KEYS = {
    "trace_id",
    "turn_id",
    "job_id",
    "request_id",
    "span_id",
    "parent_span_id",
    "tool_call_id",
    "external_request_id",
    "parallel_branch_id",
}


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class _RecordingContentSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        self.records.append(dict(record))


class _OperationalRecorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, component: str, event: str, **kwargs: Any) -> None:
        self.calls.append({"component": component, "event": event, **kwargs})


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


def _snapshot(**overrides: Any) -> ActiveSnapshot:
    values: dict[str, Any] = {
        "persona_id": uuid4(),
        "persona_name": "Main",
    }
    values.update(overrides)
    return ActiveSnapshot(**values)


def test_enter_exit_and_cleanup_emit_only_minimal_reason_and_count(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner = uuid4()
    clock = _Clock(datetime(2026, 12, 31, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(ttl_seconds=60, clock=clock)

    async def run() -> None:
        await store.start(owner, _snapshot())
        await store.stop(owner)
        await store.start(owner, _snapshot())
        clock.now += timedelta(seconds=61)
        assert await store.cleanup_expired() == 1

    asyncio.run(run())

    events = sink.find(component=EPHEMERAL_LOG_COMPONENT)
    assert [event.event for event in events] == [
        EPHEMERAL_SESSION_ENTERED,
        EPHEMERAL_SESSION_EXITED,
        EPHEMERAL_SESSION_ENTERED,
        EPHEMERAL_CLEANUP_FINISHED,
    ]
    for event in events:
        assert event.component == "ephemeral"
        assert event.level == "info"
        assert event.outcome == "ok"
        assert set(event.fields) <= _ALLOWED_FIELD_KEYS
        assert event.trace == {}

    entered = events[0]
    assert entered.reason == "user_requested"
    assert entered.fields == {"reason": "user_requested", "active_count": 1}
    assert entered.duration_ms is None

    exited = events[1]
    assert exited.reason == "explicit_delete"
    assert exited.fields == {"reason": "explicit_delete", "active_count": 0}
    assert exited.duration_ms is None

    cleanup = events[3]
    assert cleanup.reason == "ttl_expired"
    assert cleanup.fields["reason"] == "ttl_expired"
    assert cleanup.fields["purged_count"] == 1
    assert isinstance(cleanup.duration_ms, int)
    assert cleanup.duration_ms >= 0
    assert cleanup.fields["duration_ms"] == cleanup.duration_ms


def test_ttl_expiry_on_access_emits_exit_without_tracking_or_content(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner = uuid4()
    clock = _Clock(datetime(2026, 12, 31, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(ttl_seconds=60, clock=clock)

    async def run() -> None:
        await store.start(owner, _snapshot())
        clock.now += timedelta(seconds=61)
        assert (await store.status(owner)).active is False

    asyncio.run(run())

    exited = sink.find(event=EPHEMERAL_SESSION_EXITED)
    assert len(exited) == 1
    assert exited[0].reason == "ttl_expired"
    assert exited[0].fields == {"reason": "ttl_expired", "active_count": 0}
    assert exited[0].trace == {}


def test_ephemeral_events_have_no_long_term_trace_ids_with_active_trace(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    owner = uuid4()
    clock = _Clock(datetime(2026, 12, 31, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(ttl_seconds=60, clock=clock)
    trace = make_trace(
        trace_id="trace-secret-522",
        span_id="span-secret-522",
        turn_id="turn-secret-522",
        job_id="job-secret-522",
        request_id="request-secret-522",
        tool_call_id="tool-secret-522",
    )

    async def run() -> None:
        with trace_scope(trace):
            await store.start(owner, _snapshot())
            await store.stop(owner)
            await store.start(owner, _snapshot())
            clock.now += timedelta(seconds=61)
            assert await store.cleanup_expired() == 1

    asyncio.run(run())

    events = sink.find(component=EPHEMERAL_LOG_COMPONENT)
    assert len(events) == 4
    for event in events:
        assert event.trace == {}
        assert not (_LONG_TERM_TRACE_KEYS & set(event.trace))
    serialized = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    for value in (
        "trace-secret-522",
        "span-secret-522",
        "turn-secret-522",
        "job-secret-522",
        "request-secret-522",
        "tool-secret-522",
    ):
        assert value not in serialized
        assert value not in output


def test_ephemeral_logs_never_include_content_ids_or_emotion(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    owner = uuid4()
    clock = _Clock(datetime(2026, 12, 31, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(ttl_seconds=60, clock=clock)
    raw_text = "SYNTHETIC_EPHEMERAL_RAW_TEXT_522"
    reply_text = "SYNTHETIC_EPHEMERAL_REPLY_522"
    attachment_raw = b"SYNTHETIC_ATTACHMENT_BYTES_522"
    filename = "SYNTHETIC_FILENAME_522.txt"
    extracted = "SYNTHETIC_EXTRACTED_522"
    persona_name = "SYNTHETIC_PERSONA_522"
    system_prompt = "SYNTHETIC_SYSTEM_PROMPT_522"
    expression = {"emotion": "SYNTHETIC_EMOTION_522", "relationship": "SYNTHETIC_RELATIONSHIP_522"}
    ids: list[str] = [str(owner)]

    async def run() -> None:
        status = await store.start(
            owner,
            _snapshot(
                persona_name=persona_name,
                system_prompt=system_prompt,
                personality_expression="SYNTHETIC_PERSONALITY_522",
            ),
        )
        assert status.conversation_id is not None
        ids.append(str(status.conversation_id))
        parsed = ParsedAttachment(
            filename=filename,
            mime="text/plain",
            kind="text",
            size=len(attachment_raw),
            content_hash="SYNTHETIC_HASH_522",
            extracted_text=extracted,
        )
        attachment = await store.create_attachment(
            owner,
            status.conversation_id,
            parsed,
            attachment_raw,
            consent=True,
            persistence=True,
        )
        ids.append(str(attachment.id))
        turn = await store.submit(
            owner,
            uuid4(),
            raw_text,
            uuid4(),
            attachment_ids=(attachment.id,),
        )
        ids.append(str(turn.id))
        claim = await store.claim(owner, uuid4())
        assert claim is not None
        await store.finish(claim, "chat.completed", reply=reply_text)
        await store.set_expression(owner, expression)
        await store.stop(owner)
        await store.start(owner, _snapshot())
        clock.now += timedelta(seconds=61)
        assert await store.cleanup_expired() == 1

    asyncio.run(run())

    events = sink.find(component=EPHEMERAL_LOG_COMPONENT)
    assert len(events) == 4
    for event in events:
        assert set(event.fields) <= _ALLOWED_FIELD_KEYS
    serialized = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    sentinels = [
        *ids,
        raw_text,
        reply_text,
        attachment_raw.decode("ascii"),
        filename,
        extracted,
        persona_name,
        system_prompt,
        "SYNTHETIC_PERSONALITY_522",
        "SYNTHETIC_EMOTION_522",
        "SYNTHETIC_RELATIONSHIP_522",
    ]
    for sentinel in sentinels:
        assert sentinel not in serialized
        assert sentinel not in output


def test_all_content_toggles_on_never_capture_ephemeral_content() -> None:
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
    content_sink = _RecordingContentSink()
    operational = _OperationalRecorder()
    policy = ContentCapturePolicy(
        config,
        content_sink,
        operational_emit=operational,
    )
    conversation_id = str(uuid4())
    attachment_id = str(uuid4())
    payload = {
        "user_message": "SYNTHETIC_EPHEMERAL_RAW_TEXT_522",
        "assistant_response": "SYNTHETIC_EPHEMERAL_REPLY_522",
        "conversation_id": conversation_id,
        "attachment_id": attachment_id,
        "emotion": {
            "emotion": "SYNTHETIC_EMOTION_522",
            "relationship": "SYNTHETIC_RELATIONSHIP_522",
        },
    }
    for category in ContentCategory:
        assert policy.is_allowed(category, ephemeral=True) is False
        assert policy.capture(category, payload, ephemeral=True) is False
    assert content_sink.records == []
    assert operational.calls == []


def test_cleanup_failure_emits_failed_outcome_not_ok(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    owner = uuid4()
    clock = _Clock(datetime(2026, 12, 31, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(ttl_seconds=60, clock=clock)
    secret = "EXTERNAL_CLEANUP_SECRET_522"

    def fail(_owner: UUID) -> None:
        raise RuntimeError(secret)

    store.add_expire_listener(fail)

    async def run() -> None:
        await store.start(owner, _snapshot())
        clock.now += timedelta(seconds=61)
        with pytest.raises(RuntimeError):
            await store.cleanup_expired()
        assert (await store.status(owner)).active is False

    asyncio.run(run())

    events = sink.find(component=EPHEMERAL_LOG_COMPONENT)
    assert [event.event for event in events] == [
        EPHEMERAL_SESSION_ENTERED,
        EPHEMERAL_CLEANUP_FAILED,
    ]
    failed = events[1]
    assert failed.level == "warning"
    assert failed.outcome == "failed"
    assert failed.reason == "cleanup_error"
    assert failed.fields["reason"] == "cleanup_error"
    assert failed.fields["purged_count"] == 1
    assert isinstance(failed.duration_ms, int)
    assert failed.duration_ms >= 0
    assert failed.fields["duration_ms"] == failed.duration_ms
    assert failed.trace == {}
    assert sink.find(event=EPHEMERAL_CLEANUP_FINISHED) == []
    assert sink.find(component=EPHEMERAL_LOG_COMPONENT, outcome="ok") == [
        events[0]
    ]
    assert secret not in json.dumps(sink.dicts, ensure_ascii=False)
    assert secret not in stream.getvalue()
