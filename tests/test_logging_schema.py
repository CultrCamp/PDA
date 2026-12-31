"""Tests for the fixed structured logging event envelope (LOG-02)."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, fields
from datetime import UTC, datetime, timedelta, timezone
from types import MappingProxyType
from typing import Any

import pytest

from pda_logging import (
    ENVELOPE_FIELD_ORDER,
    SCHEMA_VERSION,
    EventEnvelope,
    LogLevel,
    format_utc_timestamp,
    normalize_level,
    parse_level,
)
from pda_logging.schema import validate_utc_timestamp

TIMESTAMP = "2026-12-31T00:00:00Z"


def _envelope(**overrides: Any) -> EventEnvelope:
    values: dict[str, Any] = {
        "timestamp": TIMESTAMP,
        "level": LogLevel.INFO,
        "component": "api",
        "trace": None,
        "event": "test.event",
        "message": "test",
        "outcome": "ok",
        "reason": None,
        "duration_ms": None,
        "fields": {},
    }
    values.update(overrides)
    return EventEnvelope(**values)


def test_envelope_field_order_is_fixed() -> None:
    assert ENVELOPE_FIELD_ORDER == (
        "schema_version",
        "timestamp",
        "level",
        "component",
        "trace",
        "event",
        "message",
        "outcome",
        "reason",
        "duration_ms",
        "fields",
    )
    assert tuple(item.name for item in fields(EventEnvelope)) == ENVELOPE_FIELD_ORDER

    envelope = _envelope(
        trace={"trace_id": "abc123"},
        reason="tool_outcome_unknown",
        duration_ms=142,
        fields={"turn": "t1"},
    )

    as_dict = envelope.to_dict()
    assert tuple(as_dict) == ENVELOPE_FIELD_ORDER
    assert as_dict["level"] == "info"

    raw_json = envelope.to_json()
    assert "\n" not in raw_json
    assert tuple(json.loads(raw_json)) == ENVELOPE_FIELD_ORDER


def test_schema_version_defaults_to_one_and_rejects_invalid_values() -> None:
    assert SCHEMA_VERSION == 1
    envelope = _envelope()
    assert envelope.schema_version == 1
    assert envelope.to_dict()["schema_version"] == 1

    for bad_version in (True, False, 0, 2, 1.0, "1", None):
        with pytest.raises(ValueError):
            _envelope(schema_version=bad_version)


def test_log_levels_cover_five_levels_and_parse_strictly() -> None:
    assert [level.value for level in LogLevel] == [
        "trace",
        "debug",
        "info",
        "warning",
        "error",
    ]
    for level in LogLevel:
        assert parse_level(level) is level
        assert parse_level(level.value) is level
        assert parse_level(level.value.upper()) is level

    for bad_level in ("critical", "warn", " info ", "", 10, None):
        bad_level_value: Any = bad_level
        with pytest.raises(ValueError):
            parse_level(bad_level_value)

    envelope = _envelope(level="WARNING")
    assert envelope.level is LogLevel.WARNING
    assert envelope.to_dict()["level"] == "warning"

    for bad_level in ("critical", "warn", 10):
        with pytest.raises(ValueError):
            _envelope(level=bad_level)


def test_normalize_level_falls_back_safely() -> None:
    assert normalize_level(None) is LogLevel.INFO
    assert normalize_level(None, default=LogLevel.DEBUG) is LogLevel.DEBUG
    assert normalize_level("ERROR") is LogLevel.ERROR
    assert normalize_level(LogLevel.TRACE) is LogLevel.TRACE
    assert normalize_level("critical") is LogLevel.INFO
    assert normalize_level("critical", default=LogLevel.WARNING) is LogLevel.WARNING
    invalid_value: Any = 123
    assert normalize_level(invalid_value) is LogLevel.INFO


def test_format_utc_timestamp_outputs_aware_utc_z_strings() -> None:
    generated = format_utc_timestamp()
    assert generated.endswith("Z")
    parsed_generated = datetime.fromisoformat(generated)
    assert parsed_generated.tzinfo is not None
    assert parsed_generated.utcoffset() == timedelta(0)

    utc_dt = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert format_utc_timestamp(utc_dt) == "2026-01-02T03:04:05Z"

    plus_nine = timezone(timedelta(hours=9))
    local_dt = datetime(2026, 1, 2, 3, 4, 5, tzinfo=plus_nine)
    assert format_utc_timestamp(local_dt) == "2026-01-01T18:04:05Z"

    with pytest.raises(ValueError):
        format_utc_timestamp(datetime(2026, 1, 2, 3, 4, 5))


def test_validate_utc_timestamp_accepts_only_utc_aware_iso_strings() -> None:
    assert validate_utc_timestamp(TIMESTAMP) == TIMESTAMP
    assert (
        validate_utc_timestamp("2026-12-31T00:00:00+00:00")
        == "2026-12-31T00:00:00+00:00"
    )

    for bad_timestamp in (
        "2026-12-31T00:00:00",
        "2026-12-31T00:00:00+02:00",
        "2026-12-31T00:00:00-05:00",
        "not-a-timestamp",
        "",
        123,
    ):
        bad_timestamp_value: Any = bad_timestamp
        with pytest.raises(ValueError):
            validate_utc_timestamp(bad_timestamp_value)

    for bad_timestamp in (
        "2026-12-31T00:00:00",
        "2026-12-31T00:00:00+02:00",
    ):
        with pytest.raises(ValueError):
            _envelope(timestamp=bad_timestamp)


def test_duration_ms_accepts_none_and_non_negative_integers_only() -> None:
    assert _envelope(duration_ms=None).duration_ms is None
    assert _envelope(duration_ms=0).duration_ms == 0
    assert _envelope(duration_ms=142).duration_ms == 142
    assert _envelope(duration_ms=142).to_dict()["duration_ms"] == 142

    for bad_duration in (True, False, 1.0, 1.5, -1, "1"):
        with pytest.raises(ValueError):
            _envelope(duration_ms=bad_duration)


def test_trace_and_fields_mappings_are_validated_and_copied() -> None:
    trace_source: dict[str, Any] = {"trace_id": "abc123"}
    fields_source = MappingProxyType({"turn": "t1", "count": 2})

    envelope = _envelope(trace=trace_source, fields=fields_source)
    trace_source["trace_id"] = "mutated"

    assert envelope.trace == {"trace_id": "abc123"}
    assert isinstance(envelope.fields, dict)
    assert envelope.fields == {"turn": "t1", "count": 2}

    as_dict = envelope.to_dict()
    assert as_dict["trace"] == {"trace_id": "abc123"}
    assert as_dict["fields"] == {"turn": "t1", "count": 2}
    as_dict["trace"]["trace_id"] = "changed"
    as_dict["fields"]["turn"] = "changed"
    assert envelope.trace == {"trace_id": "abc123"}
    assert envelope.fields == {"turn": "t1", "count": 2}

    assert _envelope(trace=None).to_dict()["trace"] is None
    assert _envelope(trace=MappingProxyType({"span_id": "s1"})).trace == {"span_id": "s1"}

    for bad_trace in (["x"], "trace", {"bad": object()}.keys(), {1: "x"}):
        with pytest.raises(ValueError):
            _envelope(trace=bad_trace)

    for bad_fields in (None, ["x"], "fields", {1: "x"}):
        with pytest.raises(ValueError):
            _envelope(fields=bad_fields)


def test_envelope_rejects_invalid_string_fields() -> None:
    for field_name in ("component", "event", "outcome"):
        for bad_value in ("", "   ", 1, None):
            with pytest.raises(ValueError):
                _envelope(**{field_name: bad_value})

    with pytest.raises(ValueError):
        _envelope(message=123)
    with pytest.raises(ValueError):
        _envelope(reason=123)


def test_envelope_is_frozen() -> None:
    envelope = _envelope()
    with pytest.raises(FrozenInstanceError):
        setattr(envelope, "component", "worker")  # noqa: B010


def test_from_dict_round_trip_and_string_level_normalization() -> None:
    envelope = _envelope(
        trace={"trace_id": "abc123"},
        reason="tool_outcome_unknown",
        duration_ms=0,
        fields={"turn": "t1"},
    )
    data = envelope.to_dict()
    assert EventEnvelope.from_dict(data) == envelope

    data["level"] = "WARNING"
    assert EventEnvelope.from_dict(data).level is LogLevel.WARNING

    minimal = {
        "timestamp": TIMESTAMP,
        "level": "info",
        "component": "api",
        "event": "test.event",
        "message": "test",
        "outcome": "ok",
    }
    parsed_minimal = EventEnvelope.from_dict(minimal)
    assert parsed_minimal.schema_version == 1
    assert parsed_minimal.trace is None
    assert parsed_minimal.reason is None
    assert parsed_minimal.duration_ms is None
    assert parsed_minimal.fields == {}


def test_from_dict_rejects_extra_and_missing_keys() -> None:
    data = _envelope().to_dict()

    extra = dict(data)
    extra["extra"] = "not allowed"
    with pytest.raises(ValueError):
        EventEnvelope.from_dict(extra)

    for required_name in (
        "timestamp",
        "level",
        "component",
        "event",
        "message",
        "outcome",
    ):
        missing = dict(data)
        del missing[required_name]
        with pytest.raises(ValueError):
            EventEnvelope.from_dict(missing)

    not_a_mapping: Any = ["not", "a", "mapping"]
    with pytest.raises(ValueError):
        EventEnvelope.from_dict(not_a_mapping)

    non_string_key: Any = {**data, 1: "bad"}
    with pytest.raises(ValueError):
        EventEnvelope.from_dict(non_string_key)

    for bad_key, bad_value in (
        ("schema_version", 2),
        ("timestamp", "2026-12-31T00:00:00"),
        ("level", "critical"),
        ("duration_ms", -1),
        ("trace", ["not", "a", "mapping"]),
        ("fields", None),
    ):
        invalid = dict(data)
        invalid[bad_key] = bad_value
        with pytest.raises(ValueError):
            EventEnvelope.from_dict(invalid)
