"""Tests for the audit-to-operational logging bridge (LOG-16)."""

from __future__ import annotations

import io
from collections.abc import Iterator
from typing import Any

import pytest

from pda_logging import (
    LoggingRuntimeConfig,
    configure_logging,
    shutdown_logging,
)
from pda_logging.audit_bridge import (
    AUDIT_BRIDGE_SOURCE,
    LoggingAuditBridge,
    current_bridge_depth,
    guard_audit_write,
    is_bridge_originated_event,
    is_bridge_reentrant,
    should_ignore_for_audit_write,
)
from pda_logging.logging_audit import AuditRecord
from pda_logging.schema import EventEnvelope, LogLevel
from pda_logging.testing import MemoryCaptureSink, isolated_trace_context


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)


def make_record(**overrides: Any) -> AuditRecord:
    values: dict[str, Any] = {
        "event_id": "evt-0001",
        "domain": "auth",
        "action": "login",
        "actor_scope": "user",
        "object_ref": "resource:42",
        "outcome": "ok",
    }
    values.update(overrides)
    return AuditRecord(**values)


def _configure_capture() -> MemoryCaptureSink:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    return capture


def test_committed_audit_emits_operational_event_with_bridge_markers() -> None:
    capture = _configure_capture()
    bridge = LoggingAuditBridge()
    record = make_record(
        trace_id="trace-0001",
        job_id="job-0001",
        request_id="req-0001",
        tool_call_id="tool-0001",
        policy_version="policy-v3",
    )

    result = bridge.emit_committed_audit(record, audit_record_id="audit-row-1")

    assert result is True
    events = capture.find(event="audit.auth.login")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "ok"
    assert event.fields["bridge_depth"] == 1
    assert event.fields["source"] == AUDIT_BRIDGE_SOURCE
    assert event.fields["audit_bridge"] is True
    assert event.fields["audit_record_id"] == "audit-row-1"
    assert event.fields["actor_scope"] == "user"
    assert event.fields["object_ref"] == "resource:42"
    assert event.fields["policy_version"] == "policy-v3"
    assert event.trace == {
        "trace_id": "trace-0001",
        "job_id": "job-0001",
        "request_id": "req-0001",
        "tool_call_id": "tool-0001",
    }
    assert bridge.emitted_count == 1
    assert bridge.failure_count == 0
    assert bridge.loop_blocked_count == 0


def test_trace_attaches_only_present_record_ids() -> None:
    capture = _configure_capture()
    bridge = LoggingAuditBridge()
    record = make_record(trace_id="trace-0002", job_id=None)

    assert bridge.emit_committed_audit(record) is True

    event = capture.find(event="audit.auth.login")[0]
    assert event.trace == {"trace_id": "trace-0002"}
    assert "job_id" not in event.trace
    assert "request_id" not in event.trace
    assert "tool_call_id" not in event.trace


def test_bridge_fields_never_leak_raw_secrets_or_paths() -> None:
    capture = _configure_capture()
    bridge = LoggingAuditBridge()
    record = make_record(
        actor_scope="user sk-test-secret-1234567890",
        object_ref="/home/alice/private",
        policy_version="policy-v1",
    )

    assert bridge.emit_committed_audit(record) is True

    event = capture.find(event="audit.auth.login")[0]
    serialized = event.to_json()
    assert "sk-test-secret" not in serialized
    assert "/home/alice" not in serialized
    assert event.fields["policy_version"] == "policy-v1"


def test_replaying_same_audit_record_id_never_duplicates_emission() -> None:
    capture = _configure_capture()
    bridge = LoggingAuditBridge()
    record = make_record(event_id="evt-replay")

    assert bridge.emit_committed_audit(record, audit_record_id="row-1") is True
    assert bridge.emit_committed_audit(record, audit_record_id="row-1") is False
    assert bridge.emit_committed_audit(record, audit_record_id="row-1") is False

    assert len(capture.find(event="audit.auth.login")) == 1
    assert bridge.emitted_count == 1
    assert bridge.failure_count == 0
    assert bridge.loop_blocked_count == 0


def test_default_dedup_key_uses_event_id() -> None:
    capture = _configure_capture()
    bridge = LoggingAuditBridge()
    record = make_record(event_id="evt-default-key")

    assert bridge.emit_committed_audit(record) is True
    assert bridge.emit_committed_audit(record) is False

    events = capture.find(event="audit.auth.login")
    assert len(events) == 1
    assert events[0].fields["audit_record_id"] == "evt-default-key"


def test_layer1_origin_check_refuses_bridged_record() -> None:
    capture = _configure_capture()
    bridge = LoggingAuditBridge()

    depth_record = make_record(
        event_id="evt-depth",
        metadata={"bridge_depth": 1},
    )
    source_record = make_record(
        event_id="evt-source",
        metadata={"source": AUDIT_BRIDGE_SOURCE},
    )
    flag_record = make_record(
        event_id="evt-flag",
        metadata={"audit_bridge": True},
    )

    assert bridge.emit_committed_audit(depth_record) is False
    assert bridge.emit_committed_audit(source_record) is False
    assert bridge.emit_committed_audit(flag_record) is False

    assert bridge.loop_blocked_count == 3
    assert bridge.emitted_count == 0
    assert capture.find(event="audit.auth.login") == []


def test_layer1_origin_check_detects_markers_in_events_and_fields() -> None:
    assert is_bridge_originated_event({"bridge_depth": 1}) is True
    assert is_bridge_originated_event({"source": AUDIT_BRIDGE_SOURCE}) is True
    assert is_bridge_originated_event({"audit_bridge": True}) is True
    assert is_bridge_originated_event({"bridge_depth": 0}) is False
    assert is_bridge_originated_event({"outcome": "ok"}) is False

    envelope = EventEnvelope(
        timestamp="2026-12-31T00:00:00Z",
        level=LogLevel.INFO,
        component="audit",
        event="audit.auth.login",
        message="",
        outcome="ok",
        fields={"bridge_depth": 1},
    )
    assert is_bridge_originated_event(envelope) is True


class _ReentrantSink:
    def __init__(
        self,
        bridge: LoggingAuditBridge,
        reentrant_record: AuditRecord,
        capture: MemoryCaptureSink,
    ) -> None:
        self._bridge = bridge
        self._record = reentrant_record
        self._capture = capture
        self.observed_depths: list[int] = []
        self.observed_reentrant: list[bool] = []
        self.reentrant_results: list[bool] = []

    def write(self, envelope: EventEnvelope) -> None:
        self._capture.write(envelope)
        self.observed_depths.append(current_bridge_depth())
        self.observed_reentrant.append(is_bridge_reentrant())
        self.reentrant_results.append(
            self._bridge.emit_committed_audit(self._record)
        )


def test_layer2_contextvar_depth_blocks_reentrant_bridge_during_sink() -> None:
    bridge = LoggingAuditBridge()
    first = make_record(event_id="evt-first", action="login")
    second = make_record(event_id="evt-second", action="logout")
    capture = MemoryCaptureSink()
    sink = _ReentrantSink(bridge, second, capture)
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[sink])
    )

    assert bridge.emit_committed_audit(first) is True

    assert sink.observed_depths == [1]
    assert sink.observed_reentrant == [True]
    assert sink.reentrant_results == [False]
    assert bridge.loop_blocked_count == 1
    assert bridge.emitted_count == 1
    assert capture.find(event="audit.auth.logout") == []
    assert len(capture.find(event="audit.auth.login")) == 1
    assert current_bridge_depth() == 0
    assert is_bridge_reentrant() is False


def test_layer2_reentrant_call_refused_when_depth_is_positive() -> None:
    record = make_record(event_id="evt-depth-block")
    seen: list[bool] = []

    def emitter(**kwargs: Any) -> bool:
        seen.append(is_bridge_reentrant())
        return False

    bridge = LoggingAuditBridge(emitter=emitter)
    assert bridge.emit_committed_audit(record) is False
    assert seen == [True]
    assert current_bridge_depth() == 0


def test_layer3_audit_write_path_guard_rejects_bridged_events() -> None:
    capture = _configure_capture()
    bridge = LoggingAuditBridge()
    record = make_record(event_id="evt-guard")
    assert bridge.emit_committed_audit(record, audit_record_id="row-guard") is True
    event = capture.find(event="audit.auth.login")[0]

    assert should_ignore_for_audit_write(event) is True
    assert should_ignore_for_audit_write(event.to_dict()) is True
    assert should_ignore_for_audit_write(event.fields) is True
    assert guard_audit_write(event) is True
    assert bridge.should_ignore_for_audit_write(event) is True
    assert bridge.guard_audit_write(event) is True

    assert should_ignore_for_audit_write({"audit_bridge": True}) is True
    assert should_ignore_for_audit_write({"bridge_depth": 1}) is True
    assert (
        should_ignore_for_audit_write({"source": AUDIT_BRIDGE_SOURCE}) is True
    )


def test_layer3_audit_write_path_guard_matches_bridge_dedup_keys() -> None:
    _configure_capture()
    bridge = LoggingAuditBridge()
    record = make_record(event_id="evt-key-match")
    assert bridge.emit_committed_audit(record, audit_record_id="row-key") is True

    assert should_ignore_for_audit_write({"dedup_key": "row-key"}) is True
    assert should_ignore_for_audit_write({"audit_record_id": "row-key"}) is True
    assert (
        should_ignore_for_audit_write(
            {"dedup_key": "explicit-key"},
            bridge_dedup_keys={"explicit-key"},
        )
        is True
    )
    assert (
        bridge.should_ignore_for_audit_write({"dedup_key": "row-key"}) is True
    )

    assert should_ignore_for_audit_write({"outcome": "ok"}) is False
    assert should_ignore_for_audit_write({"dedup_key": "unrelated"}) is False
    assert (
        should_ignore_for_audit_write(
            {"dedup_key": "unrelated"},
            bridge_dedup_keys={"explicit-key"},
        )
        is False
    )


def test_sink_and_emit_failure_do_not_raise_or_break_caller() -> None:
    attempts = 0

    def flaky_emitter(**kwargs: Any) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("synthetic bridge sink failure")
        return True

    bridge = LoggingAuditBridge(emitter=flaky_emitter)
    record = make_record(event_id="evt-flaky")

    assert bridge.emit_committed_audit(record) is False
    assert bridge.failure_count == 1
    assert bridge.emitted_count == 0

    assert bridge.emit_committed_audit(record) is True
    assert bridge.failure_count == 1
    assert bridge.emitted_count == 1
    assert bridge.emit_committed_audit(record) is False
    assert attempts == 2


def test_runtime_sink_failure_is_isolated_from_bridge_caller() -> None:
    class FailingSink:
        def write(self, envelope: EventEnvelope) -> None:
            raise RuntimeError("synthetic operational sink failure")

    runtime = configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[FailingSink()])
    )
    bridge = LoggingAuditBridge()
    record = make_record(event_id="evt-sink-failure")

    assert bridge.emit_committed_audit(record) is True
    assert bridge.emitted_count == 1
    assert runtime.failure_count >= 1


def test_isolated_trace_context_does_not_leak_into_bridge_trace() -> None:
    capture = _configure_capture()
    bridge = LoggingAuditBridge()
    record = make_record(event_id="evt-no-trace")

    with isolated_trace_context():
        assert bridge.emit_committed_audit(record) is True

    event = capture.find(event="audit.auth.login")[0]
    assert event.trace == {}
