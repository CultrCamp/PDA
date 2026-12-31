"""Tests for the console and JSON log formatters (LOG-06)."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError

import pytest

from pda_logging import ENVELOPE_FIELD_ORDER, EventEnvelope, LogLevel
from pda_logging.formatters import (
    ConsoleFormatter,
    ConsoleLayout,
    JsonFormatter,
    SafeFormatter,
)
from pda_logging.testing import make_envelope, make_trace

TIMESTAMP = "2026-12-31T00:00:00Z"


def test_console_formatter_emits_exactly_one_line_with_shortened_ids() -> None:
    envelope = make_envelope(
        timestamp=TIMESTAMP,
        level=LogLevel.INFO,
        component="chat",
        event="chat.turn.finished",
        message="synthetic message with\nnewline",
        outcome="ok",
        reason="timeout",
        duration_ms=142,
        trace=make_trace(
            trace_id="abcdef1234567890",
            turn_id="turn-1234567890",
            job_id="job-1234567890",
            request_id="request-1234567890",
            span_id="span-1234567890",
            tool_call_id="toolcall-1234567890",
        ).to_dict(),
        fields={
            "model": "gpt-x",
            "count": 3,
            "path": "/home/synthetic-user/secret.txt",
            "password": "synthetic-password",
        },
    )

    line = ConsoleFormatter().format_envelope(envelope)

    assert line == (
        "2026-12-31T00:00:00.000Z INFO chat chat.turn.finished outcome=ok "
        "duration_ms=142 reason=timeout trace=abcdef12 turn=turn-123 "
        "job=job-1234 request=request- span=span-123 tool_call=toolcall "
        "count=3 model=gpt-x path=secret.txt redacted_field_count=1"
    )
    assert "\n" not in line
    assert "\r" not in line
    assert "abcdef1234567890" not in line
    assert "synthetic-password" not in line
    assert "synthetic-user" not in line
    assert "synthetic message" not in line


def test_json_formatter_emits_single_line_full_ids_and_field_order() -> None:
    envelope = make_envelope(
        timestamp=TIMESTAMP,
        component="chat",
        event="chat.turn.finished",
        message="synthetic message\nline",
        outcome="ok",
        reason="timeout",
        duration_ms=142,
        trace=make_trace(
            trace_id="abcdef1234567890",
            turn_id="turn-1234567890",
            job_id="job-1234567890",
            request_id="request-1234567890",
            span_id="span-1234567890",
            tool_call_id="toolcall-1234567890",
        ).to_dict(),
        fields={
            "model": "gpt-x",
            "count": 3,
            "path": "/home/synthetic-user/secret.txt",
            "password": "synthetic-password",
        },
    )

    formatter = JsonFormatter(ConsoleLayout(id_length=2))
    line = formatter.format_envelope(envelope)

    assert "\n" not in line
    assert "\r" not in line
    data = json.loads(line)
    assert tuple(data) == ENVELOPE_FIELD_ORDER
    assert data["schema_version"] == 1
    assert data["timestamp"] == TIMESTAMP
    assert data["level"] == "info"
    assert data["component"] == "chat"
    assert data["trace"]["trace_id"] == "abcdef1234567890"
    assert data["trace"]["turn_id"] == "turn-1234567890"
    assert data["trace"]["job_id"] == "job-1234567890"
    assert data["trace"]["request_id"] == "request-1234567890"
    assert data["trace"]["span_id"] == "span-1234567890"
    assert data["trace"]["tool_call_id"] == "toolcall-1234567890"
    assert data["event"] == "chat.turn.finished"
    assert data["message"] == "synthetic message\\nline"
    assert data["outcome"] == "ok"
    assert data["reason"] == "timeout"
    assert data["duration_ms"] == 142
    assert data["fields"] == {
        "model": "gpt-x",
        "count": 3,
        "path": "secret.txt",
        "redacted_field_count": 1,
    }
    assert "synthetic-password" not in line
    assert "synthetic-user" not in line


def test_console_timezone_changes_only_display_timestamp() -> None:
    envelope = make_envelope(timestamp=TIMESTAMP)

    utc_line = ConsoleFormatter().format_envelope(envelope)
    seoul_line = ConsoleFormatter(
        ConsoleLayout(timezone="Asia/Seoul")
    ).format_envelope(envelope)

    assert utc_line.startswith("2026-12-31T00:00:00.000Z INFO ")
    assert seoul_line.startswith("2026-12-31T09:00:00.000+09:00 INFO ")
    assert envelope.timestamp == TIMESTAMP

    json_line = JsonFormatter(
        ConsoleLayout(timezone="Asia/Seoul")
    ).format_envelope(envelope)
    assert json.loads(json_line)["timestamp"] == TIMESTAMP


def test_console_layout_is_frozen_and_include_message_is_sanitized() -> None:
    layout = ConsoleLayout(include_message=True, id_length=4)
    with pytest.raises(FrozenInstanceError):
        setattr(layout, "id_length", 5)  # noqa: B010

    envelope = make_envelope(
        message="hello\nworld",
        trace=make_trace(trace_id="abcdefgh").to_dict(),
    )
    line = ConsoleFormatter(layout).format_envelope(envelope)

    assert "\n" not in line
    assert "\r" not in line
    assert 'message="hello' in line
    assert "world" in line
    assert "trace=abcd" in line
    assert "abcdefgh" not in line


def test_console_layout_validates_options() -> None:
    with pytest.raises(ValueError):
        ConsoleLayout(id_length=0)
    with pytest.raises(ValueError):
        ConsoleLayout(max_field_length=0)
    with pytest.raises(ValueError):
        ConsoleLayout(max_line_bytes=0)
    with pytest.raises(ValueError):
        ConsoleLayout(timezone="Invalid/Timezone")
    with pytest.raises(ValueError):
        ConsoleLayout(timezone="")


def test_safe_formatter_isolates_failures_without_recursion_and_counts() -> None:
    calls = 0

    def broken(envelope: EventEnvelope) -> str:
        nonlocal calls
        calls += 1
        raise RuntimeError("synthetic formatting failure")

    safe = SafeFormatter(broken)
    envelope = make_envelope(
        component="chat",
        event="chat.turn.finished",
        message="synthetic message",
    )

    line = safe.format_envelope(envelope)

    assert calls == 1
    assert safe.failure_count == 1
    assert line == (
        "event=chat.turn.finished component=chat "
        "reason=logging_format_failed"
    )
    assert "\n" not in line
    assert "\r" not in line
    assert "RuntimeError" not in line
    assert "synthetic formatting failure" not in line

    second = safe.format_envelope(envelope)
    assert second == line
    assert calls == 2
    assert safe.failure_count == 2


def test_safe_formatter_rejects_non_string_results_and_wraps_successfully() -> None:
    def returns_non_string(envelope: EventEnvelope) -> object:
        return 123

    safe = SafeFormatter(returns_non_string)
    envelope = make_envelope(component="api", event="api.request.finished")
    fallback = safe.format_envelope(envelope)
    assert fallback == (
        "event=api.request.finished component=api "
        "reason=logging_format_failed"
    )
    assert safe.failure_count == 1

    working = SafeFormatter(ConsoleFormatter())
    line = working.format_envelope(envelope)
    assert line.startswith("2026-12-31T00:00:00.000Z INFO api ")
    assert working.failure_count == 0

    json_working = SafeFormatter(JsonFormatter())
    json_line = json_working.format_envelope(envelope)
    assert tuple(json.loads(json_line)) == ENVELOPE_FIELD_ORDER
    assert json_working.failure_count == 0


def test_safe_formatter_failure_count_is_thread_safe() -> None:
    def broken(envelope: EventEnvelope) -> str:
        raise ValueError("synthetic failure")

    safe = SafeFormatter(broken)
    envelope = make_envelope(component="worker", event="job.finished")

    def fail_many(_: int) -> str:
        return safe.format_envelope(envelope)

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(fail_many, range(50)))

    assert safe.failure_count == 50
    assert all(
        result
        == "event=job.finished component=worker reason=logging_format_failed"
        for result in results
    )


def test_formatters_plug_into_standard_logging_records() -> None:
    envelope = make_envelope(
        component="api",
        event="api.request.finished",
        outcome="ok",
    )
    record = logging.LogRecord("pda", logging.INFO, "", 0, "", (), None)
    record.__dict__["envelope"] = envelope

    console = ConsoleFormatter()
    json_formatter = JsonFormatter()
    assert console.format(record) == console.format_envelope(envelope)
    assert json_formatter.format(record) == json_formatter.format_envelope(
        envelope
    )

    safe = SafeFormatter(console)
    assert safe.format(record) == console.format_envelope(envelope)
    assert safe.failure_count == 0

    message_record = logging.LogRecord(
        "pda",
        logging.INFO,
        "",
        0,
        envelope,
        (),
        None,
    )
    assert console.format(message_record) == console.format_envelope(envelope)

    class _RecordFormatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            carried = record.__dict__["envelope"]
            return f"{carried.component}:{carried.event}"

    wrapped_record_formatter = SafeFormatter(_RecordFormatter())
    assert wrapped_record_formatter.format(record) == "api:api.request.finished"
    assert wrapped_record_formatter.failure_count == 0


def test_formatters_apply_redaction_and_field_length_limits() -> None:
    long_value = "x" * 5000
    envelope = make_envelope(
        component="api",
        event="api.request.finished",
        fields={
            "password": "synthetic-password",
            "url": "https://example.invalid/path?token=synthetic",
            "path": "/home/synthetic-user/secret.txt",
            "note": "Bearer synthetic-token",
            "long": long_value,
            "count": 7,
        },
        trace=make_trace(trace_id="abcdef1234567890").to_dict(),
    )

    layout = ConsoleLayout(max_field_length=64, max_line_bytes=4096)
    console_line = ConsoleFormatter(layout).format_envelope(envelope)
    json_line = JsonFormatter(layout).format_envelope(envelope)

    for line in (console_line, json_line):
        assert "\n" not in line
        assert "\r" not in line
        assert "synthetic-password" not in line
        assert "example.invalid" not in line
        assert "synthetic-user" not in line
        assert "Bearer synthetic-token" not in line
        assert long_value not in line
        assert "password" not in line

    assert "url=<url>" in console_line
    assert 'note="Bearer <redacted>"' in console_line
    assert "path=secret.txt" in console_line
    assert "long=<truncated:len=5000>" in console_line

    data = json.loads(json_line)
    assert data["fields"]["count"] == 7
    assert data["fields"]["url"] == "<url>"
    assert data["fields"]["note"] == "Bearer <redacted>"
    assert data["fields"]["path"] == "secret.txt"
    assert data["fields"]["long"] == "<truncated:len=5000>"
    assert data["fields"]["redacted_field_count"] == 1
    assert "password" not in data["fields"]


def test_console_and_json_enforce_max_line_bytes_budget() -> None:
    fields = {f"field_{index}": "y" * 100 for index in range(20)}
    envelope = make_envelope(
        component="chat",
        event="chat.turn.finished",
        outcome="ok",
        reason="timeout",
        duration_ms=142,
        fields=fields,
        trace=make_trace(trace_id="abcdef1234567890").to_dict(),
    )

    console_line = ConsoleFormatter(
        ConsoleLayout(max_line_bytes=160)
    ).format_envelope(envelope)
    assert len(console_line.encode("utf-8")) <= 160
    assert "\n" not in console_line
    assert "\r" not in console_line
    assert console_line.startswith(
        "2026-12-31T00:00:00.000Z INFO chat chat.turn.finished outcome=ok"
    )
    assert "field_0" not in console_line

    json_line = JsonFormatter(max_line_bytes=400).format_envelope(envelope)
    assert len(json_line.encode("utf-8")) <= 400
    assert "\n" not in json_line
    assert "\r" not in json_line
    data = json.loads(json_line)
    assert tuple(data) == ENVELOPE_FIELD_ORDER
    assert data["event"] == "chat.turn.finished"
    assert data["component"] == "chat"
    assert data["fields"] == {"line_truncated": True}
    assert "field_0" not in json_line

    tight_json = JsonFormatter(max_line_bytes=80).format_envelope(envelope)
    assert len(tight_json.encode("utf-8")) <= 80
    assert "\n" not in tight_json
    tight_data = json.loads(tight_json)
    assert tight_data["event"] == "chat.turn.finished"
    assert tight_data["component"] == "chat"
