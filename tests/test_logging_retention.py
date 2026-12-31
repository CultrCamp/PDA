"""TTL/retention cleanup structured logging (LOG-33, spec §16)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from secrets import token_bytes
from typing import Self
from uuid import UUID, uuid4

import pytest

import pda_persistence.context_capture as context_capture_module
import pda_persistence.postgres as postgres_module
import pda_persistence.routing as routing_module
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import (
    MemoryCaptureSink,
    isolated_trace_context,
    make_trace,
)
from pda_persistence.chat import CleanupResult
from pda_persistence.context_capture import CaptureConfigView, PostgresContextCapture
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.postgres import PostgresChat
from pda_persistence.routing import RoutingChat
from pda_persistence.settings import ChatCipher

SECRET_TEXT_521 = "SYNTHETIC-SECRET-CONTENT-521"
SECRET_PATH_521 = "/synthetic/secret/private-521.txt"
ALLOWED_FIELDS = frozenset(
    {
        "stage",
        "processed_count",
        "deleted_count",
        "deletion_scope",
        "outcome",
        "reason",
        "duration_ms",
        "external_deletion_guaranteed",
    }
)
ALLOWED_SCOPE_KEYS = frozenset(
    {
        "messages",
        "conversations",
        "outbox_events",
        "attachments",
        "captures",
        "ephemeral_conversations",
    }
)
FORBIDDEN_CLAIMS = (
    "external_provider_deleted",
    "provider_deleted",
    "external_deletion",
    "provider_deletion",
    "backup_deleted",
    "backup_deletion",
    "all_backups_deleted",
    "immediate_backup",
    "external deletion",
    "backup deletion",
)
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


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


def _cipher() -> ChatCipher:
    return ChatCipher({1: token_bytes(32)}, active_version=1)


class _FixedTimer:
    def __init__(self, duration_ms: int) -> None:
        self._duration_ms = duration_ms

    def stop(self) -> int:
        return self._duration_ms


class _FakeChat(PostgresChat):
    def __init__(
        self,
        *,
        result: CleanupResult | None = None,
        error: Exception | None = None,
    ) -> None:
        super().__init__(None, _cipher())
        self._fake_result = result
        self._fake_error = error

    async def _cleanup_expired(self, owner_id: UUID, now: datetime) -> CleanupResult:
        del owner_id, now
        if self._fake_error is not None:
            raise self._fake_error
        assert self._fake_result is not None
        return self._fake_result


class _FakeRoutingChat(RoutingChat):
    def __init__(
        self,
        *,
        result: CleanupResult | None = None,
        error: Exception | None = None,
    ) -> None:
        super().__init__(None, _cipher(), EphemeralConversationStore())
        self._fake_result = result
        self._fake_error = error

    async def _cleanup_expired(self, owner_id: UUID, now: datetime) -> CleanupResult:
        del owner_id, now
        if self._fake_error is not None:
            raise self._fake_error
        assert self._fake_result is not None
        return self._fake_result


class _FakeMappings:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, object]]:
        return self._rows


class _FakeResult:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)


class _FakeTransaction:
    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: object,
        exc: object,
        tb: object,
    ) -> bool:
        del exc_type, exc, tb
        return False


class _FakeSession:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def begin(self) -> _FakeTransaction:
        return _FakeTransaction()

    async def execute(self, statement: object) -> _FakeResult:
        del statement
        return _FakeResult(self._rows)


def _fake_context_capture_store(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rows: list[dict[str, object]],
    retention_days: int = 7,
) -> PostgresContextCapture:
    session = _FakeSession(rows)
    store = PostgresContextCapture(lambda: session, _cipher())

    @asynccontextmanager
    async def _connection():
        yield session

    async def _get_settings(_owner_id: UUID) -> CaptureConfigView:
        return CaptureConfigView(
            enabled=True,
            retention_days=retention_days,
            default_retention_days=7,
            min_retention_days=1,
            max_retention_days=30,
            version=0,
            updated_at=None,
        )

    monkeypatch.setattr(store, "_connection", _connection)
    monkeypatch.setattr(store, "get_settings", _get_settings)
    return store


def _string_values(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _string_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item)


def _assert_safe_retention_events(sink: MemoryCaptureSink) -> None:
    for event in sink.events:
        if not event.event.startswith("retention."):
            continue
        assert set(event.fields) == ALLOWED_FIELDS
        assert event.fields["external_deletion_guaranteed"] is False
        assert event.outcome in {"ok", "partial", "failed"}
        scope = event.fields["deletion_scope"]
        assert isinstance(scope, dict)
        assert set(scope) <= ALLOWED_SCOPE_KEYS
        for key, value in event.fields.items():
            if "external" in key or "backup" in key or "provider" in key:
                assert value is False
        values = [event.event, event.message or "", event.reason or "", event.outcome]
        values.extend(_string_values(event.fields))
        for text in values:
            lowered = text.lower()
            for phrase in FORBIDDEN_CLAIMS:
                assert phrase not in lowered, f"forbidden deletion claim: {phrase}"


def test_ttl_cleanup_emits_stage_counts_scope_duration_and_outcome(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink, _stream = capture
    monkeypatch.setattr(postgres_module, "MonotonicTimer", lambda: _FixedTimer(41))
    monkeypatch.setattr(
        context_capture_module, "MonotonicTimer", lambda: _FixedTimer(43)
    )
    monkeypatch.setattr(routing_module, "MonotonicTimer", lambda: _FixedTimer(42))

    result = CleanupResult(
        messages_expired=2,
        conversations_archived=1,
        outbox_events_pruned=4,
        attachments_expired=3,
    )

    chat = _FakeChat(result=result)
    assert asyncio.run(chat.cleanup_expired(uuid4(), NOW)) == result
    finished = sink.find(event="retention.cleanup.finished")
    assert len(finished) == 1
    chat_event = finished[0]
    assert chat_event.component == "retention"
    assert chat_event.outcome == "ok"
    assert chat_event.reason == "completed"
    assert chat_event.duration_ms == 41
    assert chat_event.fields == {
        "stage": "chat_ttl",
        "processed_count": 10,
        "deleted_count": 9,
        "deletion_scope": {
            "messages": 2,
            "conversations": 1,
            "outbox_events": 4,
            "attachments": 3,
        },
        "outcome": "ok",
        "reason": "completed",
        "duration_ms": 41,
        "external_deletion_guaranteed": False,
    }
    _assert_safe_retention_events(sink)

    sink.clear()
    capture_store = _fake_context_capture_store(
        monkeypatch,
        rows=[
            {"id": uuid4(), "character_id": None},
            {"id": uuid4(), "character_id": uuid4()},
        ],
    )
    assert asyncio.run(capture_store.cleanup_expired(uuid4(), NOW)) == 2
    finished = sink.find(event="retention.cleanup.finished")
    assert len(finished) == 1
    capture_event = finished[0]
    assert capture_event.component == "retention"
    assert capture_event.outcome == "ok"
    assert capture_event.reason == "completed"
    assert capture_event.duration_ms == 43
    assert capture_event.fields == {
        "stage": "context_capture_ttl",
        "processed_count": 2,
        "deleted_count": 2,
        "deletion_scope": {"captures": 2},
        "outcome": "ok",
        "reason": "completed",
        "duration_ms": 43,
        "external_deletion_guaranteed": False,
    }
    _assert_safe_retention_events(sink)

    sink.clear()
    routing = _FakeRoutingChat(result=result)

    async def _cleanup_ephemeral() -> int:
        return 3

    monkeypatch.setattr(routing.ephemeral, "cleanup_expired", _cleanup_ephemeral)
    assert asyncio.run(routing.cleanup_expired(uuid4(), NOW)) == result
    finished = sink.find(event="retention.cleanup.finished")
    by_stage = {event.fields["stage"]: event for event in finished}
    assert set(by_stage) == {"chat_ttl", "routing_ttl"}
    assert by_stage["chat_ttl"].duration_ms == 41
    routing_event = by_stage["routing_ttl"]
    assert routing_event.component == "retention"
    assert routing_event.outcome == "ok"
    assert routing_event.reason == "completed"
    assert routing_event.duration_ms == 42
    assert routing_event.fields == {
        "stage": "routing_ttl",
        "processed_count": 13,
        "deleted_count": 12,
        "deletion_scope": {
            "messages": 2,
            "conversations": 1,
            "outbox_events": 4,
            "attachments": 3,
            "ephemeral_conversations": 3,
        },
        "outcome": "ok",
        "reason": "completed",
        "duration_ms": 42,
        "external_deletion_guaranteed": False,
    }
    _assert_safe_retention_events(sink)


def test_cleanup_failure_and_partial_are_not_ok_and_never_claim_external_or_backup_deletion(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink, stream = capture
    owner_id = uuid4()
    secret_error = (
        f"{SECRET_TEXT_521} {SECRET_PATH_521} {owner_id} {uuid4()}"
    )

    chat = _FakeChat(error=RuntimeError(secret_error))
    with pytest.raises(RuntimeError, match=SECRET_TEXT_521):
        asyncio.run(chat.cleanup_expired(owner_id, NOW))
    failed = sink.find(event="retention.cleanup.failed")
    assert len(failed) == 1
    event = failed[0]
    assert event.component == "retention"
    assert event.outcome == "failed"
    assert event.reason == "internal_error"
    assert isinstance(event.duration_ms, int)
    assert event.duration_ms >= 0
    assert event.fields["stage"] == "chat_ttl"
    assert event.fields["outcome"] == "failed"
    assert event.fields["reason"] == "internal_error"
    assert event.fields["duration_ms"] == event.duration_ms
    assert event.fields["processed_count"] == 0
    assert event.fields["deleted_count"] == 0
    assert event.fields["deletion_scope"] == {
        "messages": 0,
        "conversations": 0,
        "outbox_events": 0,
        "attachments": 0,
    }
    assert event.fields["external_deletion_guaranteed"] is False
    assert not sink.find(event="retention.cleanup.finished")
    assert SECRET_TEXT_521 not in stream.getvalue()
    assert SECRET_PATH_521 not in stream.getvalue()
    _assert_safe_retention_events(sink)

    sink.clear()
    capture_store = _fake_context_capture_store(monkeypatch, rows=[])

    async def _fail_settings(_owner_id: UUID) -> CaptureConfigView:
        raise RuntimeError(secret_error)

    monkeypatch.setattr(capture_store, "get_settings", _fail_settings)
    with pytest.raises(RuntimeError, match=SECRET_TEXT_521):
        asyncio.run(capture_store.cleanup_expired(owner_id, NOW))
    failed = sink.find(event="retention.cleanup.failed")
    assert len(failed) == 1
    event = failed[0]
    assert event.fields["stage"] == "context_capture_ttl"
    assert event.outcome == "failed"
    assert event.fields["outcome"] == "failed"
    assert event.reason == "internal_error"
    assert event.fields["deletion_scope"] == {"captures": 0}
    assert event.fields["external_deletion_guaranteed"] is False
    assert not sink.find(event="retention.cleanup.finished")
    _assert_safe_retention_events(sink)

    sink.clear()
    routing = _FakeRoutingChat(
        result=CleanupResult(
            messages_expired=2,
            conversations_archived=0,
            outbox_events_pruned=1,
            attachments_expired=0,
        )
    )

    async def _fail_ephemeral() -> int:
        raise RuntimeError(secret_error)

    monkeypatch.setattr(routing.ephemeral, "cleanup_expired", _fail_ephemeral)
    with pytest.raises(RuntimeError, match=SECRET_TEXT_521):
        asyncio.run(routing.cleanup_expired(owner_id, NOW))
    routing_events = [
        item for item in sink.events if item.fields.get("stage") == "routing_ttl"
    ]
    assert len(routing_events) == 1
    partial = routing_events[0]
    assert partial.event == "retention.cleanup.failed"
    assert partial.component == "retention"
    assert partial.outcome == "partial"
    assert partial.reason == "internal_error"
    assert isinstance(partial.duration_ms, int)
    assert partial.duration_ms >= 0
    assert partial.fields["stage"] == "routing_ttl"
    assert partial.fields["outcome"] == "partial"
    assert partial.fields["reason"] == "internal_error"
    assert partial.fields["duration_ms"] == partial.duration_ms
    assert partial.fields["processed_count"] == 3
    assert partial.fields["deleted_count"] == 3
    assert partial.fields["deletion_scope"] == {
        "messages": 2,
        "conversations": 0,
        "outbox_events": 1,
        "attachments": 0,
        "ephemeral_conversations": 0,
    }
    assert partial.fields["external_deletion_guaranteed"] is False
    assert all(item.outcome != "ok" for item in routing_events)
    assert sink.find(event="retention.cleanup.finished")[0].fields["stage"] == "chat_ttl"
    _assert_safe_retention_events(sink)

    sink.clear()
    routing_failure = _FakeRoutingChat(error=RuntimeError(secret_error))
    with pytest.raises(RuntimeError, match=SECRET_TEXT_521):
        asyncio.run(routing_failure.cleanup_expired(owner_id, NOW))
    routing_events = [
        item for item in sink.events if item.fields.get("stage") == "routing_ttl"
    ]
    assert len(routing_events) == 1
    assert routing_events[0].event == "retention.cleanup.failed"
    assert routing_events[0].outcome == "failed"
    assert routing_events[0].fields["outcome"] == "failed"
    assert not sink.find(event="retention.cleanup.finished")
    _assert_safe_retention_events(sink)


def test_retention_cleanup_logs_never_include_synthetic_content_paths_or_ids(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink, stream = capture
    owner_id = uuid4()
    conversation_id = uuid4()
    record_id = uuid4()
    trace_id = "trace-secret-521"
    turn_id = "turn-secret-521"
    job_id = "job-secret-521"
    request_id = "request-secret-521"
    secret_error = (
        f"{SECRET_TEXT_521} {SECRET_PATH_521} {owner_id} {conversation_id} {record_id}"
    )

    async def exercise() -> None:
        with isolated_trace_context(
            make_trace(
                trace_id=trace_id,
                turn_id=turn_id,
                job_id=job_id,
                request_id=request_id,
            )
        ):
            chat = _FakeChat(error=RuntimeError(secret_error))
            with pytest.raises(RuntimeError, match=SECRET_TEXT_521):
                await chat.cleanup_expired(owner_id, NOW)

            capture_store = _fake_context_capture_store(
                monkeypatch,
                rows=[{"id": record_id, "character_id": None}],
            )
            assert await capture_store.cleanup_expired(owner_id, NOW) == 1

            routing = _FakeRoutingChat(
                result=CleanupResult(messages_expired=1, outbox_events_pruned=1)
            )

            async def _cleanup_ephemeral() -> int:
                return 1

            monkeypatch.setattr(
                routing.ephemeral, "cleanup_expired", _cleanup_ephemeral
            )
            await routing.cleanup_expired(owner_id, NOW)

    asyncio.run(exercise())

    assert sink.find(event="retention.cleanup.failed")
    assert sink.find(event="retention.cleanup.finished")
    serialized = json.dumps(sink.dicts, ensure_ascii=False)
    combined = f"{serialized}\n{stream.getvalue()}"
    markers = [
        SECRET_TEXT_521,
        SECRET_PATH_521,
        str(owner_id),
        str(conversation_id),
        str(record_id),
        trace_id,
        turn_id,
        job_id,
        request_id,
    ]
    for marker in markers:
        assert marker not in combined
    _assert_safe_retention_events(sink)
