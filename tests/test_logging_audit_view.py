"""Tests for the read-only LoggingAuditView query model (LOG-17)."""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from pda_logging.audit_view import (
    AuditReaderProtocol,
    LoggingAuditView,
    LoggingAuditViewResult,
    OperationalLogRingBuffer,
)
from pda_logging.logging_audit import AuditRecord
from pda_logging.testing import make_envelope, make_trace


def make_audit(event_id: str = "evt-0001", **overrides: Any) -> AuditRecord:
    values: dict[str, Any] = {
        "event_id": event_id,
        "domain": "auth",
        "action": "login",
        "actor_scope": "user",
        "object_ref": "session:1",
        "outcome": "ok",
        "trace_id": "trace-1",
        "job_id": "job-1",
        "request_id": "req-1",
        "tool_call_id": "tool-1",
    }
    values.update(overrides)
    return AuditRecord(**values)


class FakeAuditReader:
    def __init__(self, records: Sequence[AuditRecord]) -> None:
        self._records = tuple(records)

    def query_audits(
        self,
        *,
        trace_id: str | None = None,
        job_id: str | None = None,
        request_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> list[AuditRecord]:
        query = {
            "trace_id": trace_id,
            "job_id": job_id,
            "request_id": request_id,
            "tool_call_id": tool_call_id,
        }
        provided = {
            key: value for key, value in query.items() if value is not None
        }
        return [
            record
            for record in self._records
            if any(
                getattr(record, key, None) == value
                for key, value in provided.items()
            )
        ]


class TableAuditReader:
    def __init__(self, tables: Mapping[str, Sequence[AuditRecord]]) -> None:
        self._tables = {
            name: tuple(records) for name, records in tables.items()
        }

    def query_audits(
        self,
        *,
        trace_id: str | None = None,
        job_id: str | None = None,
        request_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> dict[str, list[AuditRecord]]:
        del trace_id, job_id, request_id, tool_call_id
        return {
            name: list(records) for name, records in self._tables.items()
        }


def _write_lines(path: Path, lines: Sequence[str]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for line in lines:
            handle.write(line + "\n")


def _event_line(
    event: str,
    *,
    trace_id: str = "trace-1",
    job_id: str | None = None,
    request_id: str | None = None,
    tool_call_id: str | None = None,
    fields: Mapping[str, Any] | None = None,
    message: str = "test event",
) -> str:
    trace_kwargs: dict[str, Any] = {"trace_id": trace_id}
    if job_id is not None:
        trace_kwargs["job_id"] = job_id
    if request_id is not None:
        trace_kwargs["request_id"] = request_id
    if tool_call_id is not None:
        trace_kwargs["tool_call_id"] = tool_call_id
    return make_envelope(
        event=event,
        message=message,
        trace=make_trace(**trace_kwargs).to_dict(),
        fields=dict(fields) if fields is not None else {},
    ).to_json()


def test_view_joins_jsonl_events_and_audits_by_each_correlation_id(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "operational.jsonl"
    _write_lines(
        log_path,
        [
            _event_line(
                "chat.started",
                trace_id="trace-1",
                job_id="job-1",
                request_id="req-1",
                tool_call_id="tool-1",
            ),
            _event_line(
                "chat.other",
                trace_id="trace-2",
                job_id="job-2",
                request_id="req-2",
                tool_call_id="tool-2",
            ),
        ],
    )
    audit = make_audit("evt-1")
    other_audit = make_audit(
        "evt-2",
        trace_id="trace-2",
        job_id="job-2",
        request_id="req-2",
        tool_call_id="tool-2",
    )
    reader = FakeAuditReader([audit, other_audit])
    assert isinstance(reader, AuditReaderProtocol)
    view = LoggingAuditView(reader, log_path)

    queries = [
        ({"trace_id": "trace-1"}, "trace_id"),
        ({"job_id": "job-1"}, "job_id"),
        ({"request_id": "req-1"}, "request_id"),
        ({"tool_call_id": "tool-1"}, "tool_call_id"),
    ]
    for query_kwargs, query_key in queries:
        result = view.query(**query_kwargs)
        assert result.operational_log_source == "jsonl_file"
        assert result.operational_log_unavailable is False
        assert result.audits == (audit,)
        assert [event["event"] for event in result.operational_events] == [
            "chat.started"
        ]
        assert result.query == {query_key: query_kwargs[query_key]}


def test_jsonl_file_takes_precedence_over_ring_buffer(tmp_path: Path) -> None:
    log_path = tmp_path / "operational.jsonl"
    _write_lines(log_path, [_event_line("from.file")])
    buffer = OperationalLogRingBuffer(maxlen=5)
    buffer.append(
        make_envelope(
            event="from.buffer",
            trace=make_trace(trace_id="trace-1").to_dict(),
        )
    )
    view = LoggingAuditView(
        FakeAuditReader([]),
        operational_log_file=log_path,
        ring_buffer=buffer,
    )
    result = view.query(trace_id="trace-1")
    assert result.operational_log_source == "jsonl_file"
    assert [event["event"] for event in result.operational_events] == [
        "from.file"
    ]


def test_view_uses_ring_buffer_when_no_jsonl_file_is_configured() -> None:
    audit = make_audit("evt-1")
    other = make_audit("evt-2", trace_id="trace-2")
    buffer = OperationalLogRingBuffer(maxlen=2)
    for event_name in ("ring.1", "ring.2", "ring.3"):
        buffer.append(
            make_envelope(
                event=event_name,
                trace=make_trace(trace_id="trace-1").to_dict(),
            )
        )
    view = LoggingAuditView(
        FakeAuditReader([audit, other]),
        ring_buffer=buffer,
    )
    result = view.query(trace_id="trace-1")
    assert result.operational_log_source == "ring_buffer"
    assert result.operational_log_unavailable is False
    assert result.audits == (audit,)
    assert [event["event"] for event in result.operational_events] == [
        "ring.2",
        "ring.3",
    ]


def test_missing_jsonl_file_falls_back_to_ring_buffer(tmp_path: Path) -> None:
    buffer = OperationalLogRingBuffer(maxlen=5)
    buffer.append(
        make_envelope(
            event="fallback.event",
            trace=make_trace(trace_id="trace-1").to_dict(),
        )
    )
    view = LoggingAuditView(
        FakeAuditReader([]),
        tmp_path / "missing.jsonl",
        ring_buffer=buffer,
    )
    result = view.query(trace_id="trace-1")
    assert result.operational_log_source == "ring_buffer"
    assert result.operational_log_unavailable is False
    assert [event["event"] for event in result.operational_events] == [
        "fallback.event"
    ]


def test_missing_or_unreadable_jsonl_file_returns_audits_with_degradation(
    tmp_path: Path,
) -> None:
    audit = make_audit("evt-1")
    reader = FakeAuditReader([audit])

    missing = LoggingAuditView(reader, tmp_path / "missing.jsonl")
    missing_result = missing.query(trace_id="trace-1")
    assert missing_result.audits == (audit,)
    assert missing_result.operational_events == ()
    assert missing_result.operational_log_unavailable is True
    assert missing_result.operational_log_source == "unavailable"

    directory = tmp_path / "not-a-file"
    directory.mkdir()
    unreadable = LoggingAuditView(reader, directory)
    unreadable_result = unreadable.query(trace_id="trace-1")
    assert unreadable_result.audits == (audit,)
    assert unreadable_result.operational_events == ()
    assert unreadable_result.operational_log_unavailable is True
    assert unreadable_result.operational_log_source == "unavailable"

    no_source = LoggingAuditView(reader)
    no_source_result = no_source.query(trace_id="trace-1")
    assert no_source_result.audits == (audit,)
    assert no_source_result.operational_events == ()
    assert no_source_result.operational_log_unavailable is True
    assert no_source_result.operational_log_source == "unavailable"


def test_view_reads_mapping_of_existing_audit_tables() -> None:
    auth = make_audit("evt-auth", domain="auth", action="login")
    provider = make_audit("evt-provider", domain="provider", action="call")
    tool = make_audit("evt-tool", domain="tool", action="invoke")
    notification = make_audit(
        "evt-notification", domain="notification", action="send"
    )
    unknown = make_audit("evt-unknown", domain="auth", action="login")
    reader = TableAuditReader(
        {
            "auth_audit": [auth],
            "provider_audit": [provider],
            "tool_audit": [tool],
            "notification_audit": [notification],
            "other_audit": [unknown],
        }
    )
    result = LoggingAuditView(reader).query(trace_id="trace-1")
    assert [record.event_id for record in result.audits] == [
        "evt-auth",
        "evt-provider",
        "evt-tool",
        "evt-notification",
    ]


def test_ring_buffer_is_bounded_thread_safe_and_sanitizes_entries() -> None:
    buffer = OperationalLogRingBuffer(maxlen=3)
    for index in range(5):
        buffer.append(
            make_envelope(
                event=f"event.{index}",
                trace=make_trace(trace_id="trace-1").to_dict(),
            )
        )
    assert buffer.maxlen == 3
    assert len(buffer) == 3
    snapshot = buffer.snapshot()
    assert [event["event"] for event in snapshot] == [
        "event.2",
        "event.3",
        "event.4",
    ]

    snapshot[0]["event"] = "mutated"
    assert buffer.snapshot()[0]["event"] == "event.2"

    buffer.append(
        {
            "event": "sensitive.event",
            "password": "hunter2",
            "fields": {
                "api_key": "sk-test-secret-1234567890",
                "safe": "value",
            },
        }
    )
    entry = buffer.snapshot()[-1]
    assert "password" not in entry
    assert "api_key" not in entry["fields"]
    assert "hunter2" not in repr(entry)
    assert "sk-test-secret" not in repr(entry)

    buffer.clear()
    assert buffer.snapshot() == []
    assert len(buffer) == 0

    concurrent = OperationalLogRingBuffer(maxlen=25)

    def worker(worker_id: int) -> None:
        for index in range(50):
            concurrent.append({"event": f"w{worker_id}.{index}"})

    threads = [
        threading.Thread(target=worker, args=(worker_id,))
        for worker_id in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    concurrent_snapshot = concurrent.snapshot()
    assert len(concurrent_snapshot) == 25
    assert len({event["event"] for event in concurrent_snapshot}) == 25


def test_malformed_jsonl_lines_are_skipped_and_no_sensitive_data_leaks(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "operational.jsonl"
    good_line = _event_line(
        "chat.finished",
        fields={
            "password": "hunter2",
            "api_key": "sk-test-secret-1234567890",
            "safe": "ok",
        },
        message=(
            "failed at /home/alice/private using "
            "https://example.com?token=abc"
        ),
    )
    sensitive_line = json.dumps(
        {
            "schema_version": 1,
            "timestamp": "2026-12-31T00:00:00Z",
            "level": "info",
            "component": "test",
            "trace": {"trace_id": "trace-1"},
            "event": "auth.event",
            "message": "Bearer secret-token-value",
            "outcome": "ok",
            "reason": None,
            "duration_ms": None,
            "fields": {},
            "password": "hunter2",
            "authorization": "Bearer secret-token-value",
        }
    )
    _write_lines(
        log_path,
        [
            good_line,
            "{not valid json",
            "",
            "[1, 2, 3]",
            sensitive_line,
        ],
    )
    view = LoggingAuditView(FakeAuditReader([]), log_path)
    result = view.query(trace_id="trace-1")
    assert result.operational_log_source == "jsonl_file"
    assert result.operational_log_unavailable is False
    assert [event["event"] for event in result.operational_events] == [
        "chat.finished",
        "auth.event",
    ]
    serialized = json.dumps(result.operational_events)
    for secret in (
        "hunter2",
        "sk-test-secret-1234567890",
        "Bearer secret-token-value",
        "/home/alice",
        "token=abc",
    ):
        assert secret not in serialized
    first_event = result.operational_events[0]
    assert first_event["fields"]["safe"] == "ok"
    assert "password" not in first_event["fields"]
    assert "api_key" not in first_event["fields"]
    second_event = result.operational_events[1]
    assert "password" not in second_event
    assert "authorization" not in second_event


def test_oversized_integer_literal_line_is_skipped_without_failing_query(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "operational.jsonl"
    oversized_integer_line = '{"event":"e","n":' + "1" * 5000 + "}"
    _write_lines(
        log_path,
        [
            _event_line("before.event", trace_id="trace-1"),
            oversized_integer_line,
            _event_line("after.event", trace_id="trace-1"),
        ],
    )
    view = LoggingAuditView(FakeAuditReader([]), log_path)
    result = view.query(trace_id="trace-1")
    assert result.operational_log_source == "jsonl_file"
    assert result.operational_log_unavailable is False
    assert [event["event"] for event in result.operational_events] == [
        "before.event",
        "after.event",
    ]


def test_invalid_utf8_byte_on_one_line_does_not_discard_rest_of_file(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "operational.jsonl"
    with log_path.open("wb") as handle:
        handle.write(
            (_event_line("before.event", trace_id="trace-1") + "\n").encode(
                "utf-8"
            )
        )
        handle.write(b'{"event":"broken","message":"\xff\xfe"}\n')
        handle.write(
            (_event_line("after.event", trace_id="trace-1") + "\n").encode(
                "utf-8"
            )
        )
    view = LoggingAuditView(FakeAuditReader([]), log_path)
    result = view.query(trace_id="trace-1")
    assert result.operational_log_source == "jsonl_file"
    assert result.operational_log_unavailable is False
    assert [event["event"] for event in result.operational_events] == [
        "before.event",
        "after.event",
    ]


def test_mixed_case_trace_id_matches_jsonl_and_ring_buffer_while_redacting(
    tmp_path: Path,
) -> None:
    trace_id = "dZ4qLm8pR2vXnT7bK9wYa1Cd"
    assert len(trace_id) == 24
    log_path = tmp_path / "operational.jsonl"
    _write_lines(
        log_path,
        [
            _event_line(
                "file.event",
                trace_id=trace_id,
                fields={
                    "password": "hunter2",
                    "api_key": "sk-test-secret-1234567890",
                    "safe": "ok",
                },
            )
        ],
    )
    file_view = LoggingAuditView(FakeAuditReader([]), log_path)
    file_result = file_view.query(trace_id=trace_id)
    assert file_result.operational_log_source == "jsonl_file"
    assert [event["event"] for event in file_result.operational_events] == [
        "file.event"
    ]
    file_event = file_result.operational_events[0]
    assert file_event["trace"]["trace_id"] == trace_id
    assert "password" not in file_event["fields"]
    assert "api_key" not in file_event["fields"]
    file_serialized = json.dumps(file_result.operational_events)
    assert "hunter2" not in file_serialized
    assert "sk-test-secret" not in file_serialized

    buffer = OperationalLogRingBuffer(maxlen=5)
    buffer.append(
        make_envelope(
            event="ring.event",
            trace=make_trace(trace_id=trace_id).to_dict(),
            fields={
                "password": "hunter2",
                "api_key": "sk-test-secret-1234567890",
                "safe": "ok",
            },
        )
    )
    ring_view = LoggingAuditView(FakeAuditReader([]), ring_buffer=buffer)
    ring_result = ring_view.query(trace_id=trace_id)
    assert ring_result.operational_log_source == "ring_buffer"
    assert [event["event"] for event in ring_result.operational_events] == [
        "ring.event"
    ]
    ring_event = ring_result.operational_events[0]
    assert ring_event["trace"]["trace_id"] == trace_id
    assert "password" not in ring_event["fields"]
    assert "api_key" not in ring_event["fields"]
    ring_serialized = json.dumps(ring_result.operational_events)
    assert "hunter2" not in ring_serialized
    assert "sk-test-secret" not in ring_serialized


def test_legacy_audit_rows_without_newer_optional_fields_read_without_backfill(
    tmp_path: Path,
) -> None:
    legacy = AuditRecord(
        event_id="evt-legacy-1",
        domain="notification",
        action="channel.updated",
        actor_scope="owner",
        object_ref="notification:1",
        outcome="ok",
        trace_id="trace-legacy-1",
    )
    assert legacy.metadata == {}
    assert legacy.reason is None
    assert legacy.policy_version is None
    assert legacy.job_id is None
    assert legacy.request_id is None
    assert legacy.tool_call_id is None

    reader = TableAuditReader(
        {
            "auth_audit": [],
            "provider_audit": [],
            "tool_audit": [],
            "notification_audit": [legacy],
        }
    )
    view = LoggingAuditView(reader, tmp_path / "missing.jsonl")

    result = view.query(trace_id="trace-legacy-1")
    assert result.audits == (legacy,)
    assert result.audits[0].metadata == {}
    assert result.audits[0].policy_version is None
    assert result.audits[0].reason is None
    assert result.operational_events == ()
    assert result.operational_log_unavailable is True
    assert result.operational_log_source == "unavailable"

    # Querying newer optional correlation fields on legacy rows neither raises
    # nor mutates/backfills the stored record.
    by_request = view.query(request_id="req-absent")
    assert by_request.audits == ()
    assert legacy.metadata == {}
    assert not hasattr(view, "backfill")


def test_view_exposes_only_read_only_query_api() -> None:
    view = LoggingAuditView(FakeAuditReader([]))
    public_methods = {
        name
        for name in dir(view)
        if not name.startswith("_") and callable(getattr(view, name))
    }
    assert public_methods == {"query"}
    for forbidden in (
        "write",
        "write_audit",
        "append",
        "replay",
        "reconcile",
        "reconcile_receipts",
        "delete",
        "clear",
        "update",
        "mutate",
        "set_policy",
        "policy",
        "backfill",
    ):
        assert not hasattr(view, forbidden)
    assert LoggingAuditViewResult.__dataclass_params__.frozen  # type: ignore[attr-defined]


def test_query_requires_at_least_one_correlation_id() -> None:
    view = LoggingAuditView(FakeAuditReader([]))
    with pytest.raises(ValueError):
        view.query()
    with pytest.raises(ValueError):
        view.query(trace_id=" ")
