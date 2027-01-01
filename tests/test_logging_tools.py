"""Tool call lifecycle logging and ten-state outcomes (LOG-28, spec §12)."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import JsonValue

from pda_agent_runtime.tool_outcomes import (
    NO_AUTO_RETRY_OUTCOMES,
    TOOL_CALL_CANCELLED_EVENT,
    TOOL_CALL_CLAIMED_EVENT,
    TOOL_CALL_DENIED_EVENT,
    TOOL_CALL_EXPIRED_EVENT,
    TOOL_CALL_FINISHED_EVENT,
    TOOL_CALL_PROPOSED_EVENT,
    TOOL_CALL_SKIPPED_EVENT,
    TOOL_CALL_SUMMARY_EVENT,
    ZERO_SIDE_EFFECT_OUTCOMES,
    ToolOutcome,
    ToolUnknownReason,
    _permission_filter_fields,
    emit_tool_call_cancelled,
    emit_tool_call_claimed,
    emit_tool_call_denied,
    emit_tool_call_expired,
    emit_tool_call_finished,
    emit_tool_call_proposed,
    emit_tool_call_skipped,
    emit_tool_call_summary,
    tool_outcome_allows_automatic_retry,
    tool_outcome_guarantees_no_side_effects,
    tool_outcome_to_audit_status,
    tool_unknown_reason_for_code,
)
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import MemoryCaptureSink
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import LLMToolCall
from pda_security.permission_filter import MCPPermissionVerdict
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolError,
    ToolOutputInvalid,
    ToolRegistry,
    ToolUnavailable,
    Trace,
    content_hash,
)
from pda_worker.chat_tools import (
    MAX_TOOL_ERROR_REASON_CHARS,
    MAX_TOOL_RESULT_BYTES,
    _bounded_error_reason,
    build_chat_tool_session,
    tool_alias,
)
from test_chat_tool_boundaries import (
    _monitoring_manager,
    _RecordingPermissionFilter,
    _service,
    _user_mcp_manager,
    _worker,
)
from test_chat_tool_loop import _claim, _FakeStore, _ScriptedProvider

_SAFE_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ALL_OUTCOMES = {
    "proposed",
    "denied",
    "expired",
    "claimed",
    "cancelled",
    "skipped",
    "succeeded",
    "failed",
    "timeout",
    "unknown",
}


class _ValueArguments(ToolArguments):
    value: str = ""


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


def _tool_events(sink: MemoryCaptureSink) -> list[Any]:
    return [event for event in sink.events if event.component == "tool"]


def _principal(owner) -> Principal:
    return Principal(
        owner_id=owner,
        session_id=None,
        mode="enforce",
        authenticated=True,
        role="owner",
        source="agent",
    )


def test_tool_outcome_enum_has_all_ten_explicit_states() -> None:
    assert {outcome.value for outcome in ToolOutcome} == _ALL_OUTCOMES
    assert len(ToolOutcome) == 10
    assert str(ToolOutcome.PROPOSED) == "proposed"
    assert ToolOutcome.TIMEOUT.value == "timeout"


def test_tool_unknown_reason_enum_has_all_explicit_reasons() -> None:
    assert {reason.value for reason in ToolUnknownReason} == {
        "transport_error",
        "process_exit",
        "ambiguous_response",
        "slot_unknown",
        "internal_error",
        "timeout",
        "cancelled",
        "adapter_error",
        "invalid_result",
    }
    assert len(ToolUnknownReason) == 9


def test_tool_outcome_to_audit_status_maps_without_new_audit_values() -> None:
    existing_audit_values = {"proposed", "claimed", "succeeded", "unknown", "denied"}
    for outcome in ToolOutcome:
        assert tool_outcome_to_audit_status(outcome) in existing_audit_values
    assert tool_outcome_to_audit_status(ToolOutcome.PROPOSED) == "proposed"
    assert tool_outcome_to_audit_status(ToolOutcome.CLAIMED) == "claimed"
    assert tool_outcome_to_audit_status(ToolOutcome.SUCCEEDED) == "succeeded"
    assert tool_outcome_to_audit_status(ToolOutcome.FAILED) == "succeeded"
    assert tool_outcome_to_audit_status(ToolOutcome.TIMEOUT) == "unknown"
    assert tool_outcome_to_audit_status(ToolOutcome.UNKNOWN) == "unknown"
    assert tool_outcome_to_audit_status(ToolOutcome.DENIED) == "denied"
    assert tool_outcome_to_audit_status(ToolOutcome.EXPIRED) == "denied"
    assert tool_outcome_to_audit_status(ToolOutcome.CANCELLED) == "denied"
    assert tool_outcome_to_audit_status(ToolOutcome.SKIPPED) == "denied"
    with pytest.raises(ValueError):
        tool_outcome_to_audit_status(cast(ToolOutcome, "not-a-state"))


def test_tool_outcome_invariants_zero_side_effect_and_no_auto_retry() -> None:
    assert ZERO_SIDE_EFFECT_OUTCOMES == {
        ToolOutcome.SKIPPED,
        ToolOutcome.EXPIRED,
        ToolOutcome.CANCELLED,
    }
    for outcome in ZERO_SIDE_EFFECT_OUTCOMES:
        assert tool_outcome_guarantees_no_side_effects(outcome)
    for outcome in set(ToolOutcome) - ZERO_SIDE_EFFECT_OUTCOMES:
        assert not tool_outcome_guarantees_no_side_effects(outcome)
    assert {ToolOutcome.TIMEOUT, ToolOutcome.UNKNOWN} <= NO_AUTO_RETRY_OUTCOMES
    assert not tool_outcome_allows_automatic_retry(ToolOutcome.TIMEOUT)
    assert not tool_outcome_allows_automatic_retry(ToolOutcome.UNKNOWN)
    assert not tool_outcome_allows_automatic_retry(ToolOutcome.CANCELLED)
    assert tool_outcome_allows_automatic_retry(ToolOutcome.SUCCEEDED)


def test_tool_unknown_reason_for_code_classifies_safe_codes() -> None:
    assert (
        tool_unknown_reason_for_code("tool_adapter_failed")
        is ToolUnknownReason.ADAPTER_ERROR
    )
    assert (
        tool_unknown_reason_for_code("execution_failed")
        is ToolUnknownReason.ADAPTER_ERROR
    )
    assert (
        tool_unknown_reason_for_code("transport_error")
        is ToolUnknownReason.TRANSPORT_ERROR
    )
    assert (
        tool_unknown_reason_for_code("tool_output_invalid")
        is ToolUnknownReason.INVALID_RESULT
    )
    assert (
        tool_unknown_reason_for_code("tool_timeout")
        is ToolUnknownReason.TIMEOUT
    )
    assert (
        tool_unknown_reason_for_code("execution_timeout")
        is ToolUnknownReason.TIMEOUT
    )
    assert (
        tool_unknown_reason_for_code("execution_cancelled")
        is ToolUnknownReason.CANCELLED
    )
    assert (
        tool_unknown_reason_for_code("process_exit")
        is ToolUnknownReason.PROCESS_EXIT
    )
    assert (
        tool_unknown_reason_for_code("slot_unknown")
        is ToolUnknownReason.SLOT_UNKNOWN
    )
    assert (
        tool_unknown_reason_for_code("unexpected_code")
        is ToolUnknownReason.INTERNAL_ERROR
    )


def test_permission_filter_fields_drop_unsafe_values() -> None:
    assert _permission_filter_fields(
        permission_filter_verdict="approved",
        filter_version="v1:abcdef0123456789",
        filter_latency_ms=4,
    ) == {
        "permission_filter_verdict": "approved",
        "filter_version": "v1:abcdef0123456789",
        "filter_latency_ms": 4,
    }
    for unsafe_version in (
        "v1 bad",
        "v1\nbad",
        "v1\tbad",
        "v" * 65,
        " v1",
        "v1/../x",
        "",
    ):
        fields = _permission_filter_fields(
            permission_filter_verdict="approved",
            filter_version=unsafe_version,
        )
        assert "filter_version" not in fields
    for invalid_verdict in ("allow", "APPROVED", "approved ", "", "denied; drop"):
        fields = _permission_filter_fields(permission_filter_verdict=invalid_verdict)
        assert "permission_filter_verdict" not in fields
    assert "filter_latency_ms" not in _permission_filter_fields(filter_latency_ms=-1)
    assert "filter_latency_ms" not in _permission_filter_fields(filter_latency_ms=True)


def test_bounded_error_reason_handles_lone_surrogates() -> None:
    assert _bounded_error_reason("bad \ud800 reason") == "bad ? reason"
    long_reason = _bounded_error_reason("x" * 1500 + "\ud800")
    assert len(long_reason) == MAX_TOOL_ERROR_REASON_CHARS
    assert "\ud800" not in long_reason


def test_structured_lifecycle_events_emit_all_states_and_link_ids(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture
    request_id = "request-519"
    trace_id = "trace-519"
    attempt = 2
    emit_tool_call_proposed(
        tool_call_id="call-1",
        tool_id="tool.one",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
    )
    emit_tool_call_denied(
        tool_call_id="call-1",
        tool_id="tool.one",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        reason="policy_missing",
    )
    emit_tool_call_expired(
        tool_call_id="call-1",
        tool_id="tool.one",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        reason="tool_call_expired",
    )
    emit_tool_call_claimed(
        tool_call_id="call-1",
        tool_id="tool.one",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        reason="execution_claimed",
    )
    emit_tool_call_cancelled(
        tool_call_id="call-1",
        tool_id="tool.one",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        reason="cancelled",
    )
    emit_tool_call_skipped(
        tool_call_id="call-1",
        tool_id="tool.one",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        reason="tool_call_already_claimed",
    )
    emit_tool_call_finished(
        tool_call_id="call-2",
        tool_id="tool.two",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        outcome=ToolOutcome.SUCCEEDED,
        reason="succeeded",
        duration_ms=5,
    )
    emit_tool_call_finished(
        tool_call_id="call-3",
        tool_id="tool.two",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        outcome=ToolOutcome.FAILED,
        reason="tool_result_error",
        duration_ms=6,
    )
    emit_tool_call_finished(
        tool_call_id="call-4",
        tool_id="tool.two",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        outcome=ToolOutcome.TIMEOUT,
        reason="tool_timeout",
        duration_ms=7,
    )
    emit_tool_call_finished(
        tool_call_id="call-5",
        tool_id="tool.two",
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        outcome=ToolOutcome.UNKNOWN,
        reason="tool_adapter_failed",
        duration_ms=8,
        unknown_reason=ToolUnknownReason.TRANSPORT_ERROR,
    )
    for _ in range(2):
        emit_tool_call_summary(
            tool_call_id="call-2",
            tool_id="tool.two",
            request_id=request_id,
            trace_id=trace_id,
            attempt=attempt,
            outcome=ToolOutcome.SUCCEEDED,
            reason="succeeded",
            duration_ms=5,
            effect_class="read",
            policy_version=3,
        )

    events = _tool_events(sink)
    names = [event.event for event in events]
    assert TOOL_CALL_PROPOSED_EVENT in names
    assert TOOL_CALL_DENIED_EVENT in names
    assert TOOL_CALL_EXPIRED_EVENT in names
    assert TOOL_CALL_CLAIMED_EVENT in names
    assert TOOL_CALL_CANCELLED_EVENT in names
    assert TOOL_CALL_SKIPPED_EVENT in names
    assert TOOL_CALL_FINISHED_EVENT in names
    assert TOOL_CALL_SUMMARY_EVENT in names
    assert len([event for event in events if event.event == TOOL_CALL_SUMMARY_EVENT]) == 1
    assert all(event.component == "tool" for event in events)
    for event in events:
        assert event.fields["tool_call_id"]
        assert event.fields["tool_id"]
        assert event.fields["request_id"] == "request-519"
        assert event.fields["trace_id"] == "trace-519"
        assert event.fields["attempt"] == 2
        if event.reason is not None:
            assert _SAFE_REASON_RE.fullmatch(event.reason)
        assert "result_sha256" not in event.fields
    finished = {
        event.fields["tool_call_id"]: event
        for event in events
        if event.event == TOOL_CALL_FINISHED_EVENT
    }
    assert finished["call-2"].outcome == "succeeded"
    assert finished["call-2"].duration_ms == 5
    assert finished["call-3"].outcome == "failed"
    assert finished["call-3"].duration_ms == 6
    assert finished["call-4"].outcome == "timeout"
    assert finished["call-4"].duration_ms == 7
    assert "unknown_reason" not in finished["call-4"].fields
    assert finished["call-5"].outcome == "unknown"
    assert finished["call-5"].duration_ms == 8
    assert finished["call-5"].fields["unknown_reason"] == "transport_error"
    summary = next(
        event for event in events if event.event == TOOL_CALL_SUMMARY_EVENT
    )
    assert summary.fields["outcome"] == "succeeded"
    assert summary.fields["effect_class"] == "read"
    assert summary.fields["policy_version"] == 3
    assert summary.fields["has_structured_content"] is False
    assert summary.fields["is_error"] is False


def test_chat_tool_lifecycle_links_ids_and_never_logs_sensitive_tool_data(
    tmp_path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture

    async def exercise() -> None:
        owner = uuid4()
        manager, transport = await _monitoring_manager(
            owner,
            results={
                "status": {
                    "state": "ok",
                    "note": "synthetic-sensitive-999",
                }
            },
        )
        service, tool_store = _service(owner)
        alias = tool_alias("monitoring.status")
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-1",
                            name=alias,
                            arguments='{"payload":{"target":"synthetic-argument-888"}}',
                        ),
                    )
                },
                {"deltas": ("상태는 정상입니다.",)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "상태")])
        worker = _worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            service,
            manager,
            result_allowlists={"monitoring.status": {"state", "note"}},
        )

        with caplog.at_level(logging.INFO):
            assert await worker.tick() is True
        assert transport.calls == [
            ("status", {"payload": {"target": "synthetic-argument-888"}})
        ]
        assert [audit.event for audit in tool_store.audit] == [
            "proposed",
            "claimed",
            "succeeded",
        ]

        events = _tool_events(sink)
        names = [event.event for event in events]
        assert names.count(TOOL_CALL_PROPOSED_EVENT) == 1
        assert names.count(TOOL_CALL_CLAIMED_EVENT) == 1
        assert names.count(TOOL_CALL_FINISHED_EVENT) == 1
        assert names.count(TOOL_CALL_SUMMARY_EVENT) == 1
        finished = next(
            event for event in events if event.event == TOOL_CALL_FINISHED_EVENT
        )
        assert finished.outcome == "succeeded"
        assert finished.fields["tool_call_id"] == "call-1"
        assert finished.fields["tool_id"] == "monitoring.status"
        assert finished.fields["request_id"] == str(provider.requests[0].request_id)
        assert finished.fields["trace_id"] == str(claim.turn.trace_id)
        assert "attempt" not in finished.fields
        assert isinstance(finished.duration_ms, int)
        assert finished.duration_ms >= 0
        summary = next(
            event for event in events if event.event == TOOL_CALL_SUMMARY_EVENT
        )
        assert summary.fields["outcome"] == "succeeded"
        assert summary.fields["effect_class"] == "read"
        assert summary.fields["tool_call_id"] == "call-1"

        redacted_result = {
            "state": "ok",
            "note": "synthetic-sensitive-999",
        }
        digest = content_hash(redacted_result)
        tool_text = "\n".join(event.to_json() for event in events)
        assert "synthetic-argument-888" not in tool_text
        assert "synthetic-sensitive-999" not in tool_text
        assert digest not in tool_text
        assert "result_sha256" not in tool_text
        assert "synthetic-argument-888" not in stream.getvalue()
        assert "synthetic-sensitive-999" not in stream.getvalue()
        assert digest not in stream.getvalue()
        assert all(
            "synthetic-argument-888" not in record.getMessage()
            and "synthetic-sensitive-999" not in record.getMessage()
            and digest not in record.getMessage()
            for record in caplog.records
        )

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("failure", "expected_outcome", "expected_reason", "expected_audit_code"),
    [
        ("timeout", "timeout", "tool_timeout", "execution_timeout"),
        ("adapter", "unknown", "tool_adapter_failed", "execution_failed"),
    ],
)
def test_timeout_and_unknown_never_auto_retry_and_hide_external_errors(
    tmp_path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
    failure: str,
    expected_outcome: str,
    expected_reason: str,
    expected_audit_code: str,
) -> None:
    sink, stream = capture

    async def exercise() -> None:
        owner = uuid4()
        calls: list[bool] = []

        async def invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            calls.append(True)
            if failure == "timeout":
                await asyncio.sleep(0.05)
                return {"late": "synthetic-late-result-519"}
            raise OSError("synthetic external exception detail 519")

        tool = RegisteredTool(
            ToolDefinition(
                tool_id="fixture",
                effect=Effect.TASK_READ,
                argument_type=_ValueArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            invoke,
        )
        service, tool_store = _service(owner, extra=[tool], timeout=0.01)
        call = LLMToolCall(
            id="call-1",
            name=tool_alias("fixture"),
            arguments='{"value":"synthetic-argument-519"}',
        )
        provider = _ScriptedProvider(
            [
                {"tool_calls": (call,)},
                {"tool_calls": (call,)},
                {"deltas": ("중복 실행하지 않았습니다.",)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "실행")])
        worker = _worker(tmp_path, owner, claim, store, provider, service)

        with caplog.at_level(logging.INFO):
            assert await worker.tick() is True
        assert len(calls) == 1
        assert [audit.event for audit in tool_store.audit] == [
            "proposed",
            "claimed",
            "unknown",
            "denied",
        ]
        assert tool_store.audit[-2].code == expected_audit_code
        assert tool_store.audit[-1].code == "tool_outcome_unknown"

        events = _tool_events(sink)
        finished = [
            event for event in events if event.event == TOOL_CALL_FINISHED_EVENT
        ]
        assert len(finished) == 1
        event = finished[0]
        assert event.outcome == expected_outcome
        assert event.reason == expected_reason
        assert isinstance(event.duration_ms, int)
        assert event.duration_ms >= 0
        expected_unknown_reason = (
            "adapter_error" if expected_outcome == "unknown" else "timeout"
        )
        assert event.fields["unknown_reason"] == expected_unknown_reason
        skipped = [event for event in events if event.event == TOOL_CALL_SKIPPED_EVENT]
        assert len(skipped) == 1
        assert skipped[0].reason == "tool_outcome_unknown"
        assert not tool_outcome_allows_automatic_retry(ToolOutcome.TIMEOUT)
        assert not tool_outcome_allows_automatic_retry(ToolOutcome.UNKNOWN)

        sensitive = (
            "synthetic-argument-519",
            "synthetic external exception detail 519",
            "synthetic-late-result-519",
        )
        tool_text = "\n".join(event.to_json() for event in events)
        for value in sensitive:
            assert value not in tool_text
            assert value not in stream.getvalue()
            assert value not in caplog.text
        assert "result_sha256" not in tool_text

    asyncio.run(exercise())


def test_pre_execution_denials_emit_denied_and_never_dispatch(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()
        invoked: list[bool] = []

        async def invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            invoked.append(True)
            return {"ok": True}

        immutable = RegisteredTool(
            ToolDefinition(
                tool_id="server.write",
                effect=Effect.SERVER_WRITE,
                argument_type=_ValueArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"server"}),
            ),
            invoke,
        )
        scoped = RegisteredTool(
            ToolDefinition(
                tool_id="fixture",
                effect=Effect.TASK_READ,
                argument_type=_ValueArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            invoke,
        )
        service = ToolService(MemoryToolStore(), ToolRegistry([immutable, scoped]))
        principal = _principal(owner)

        async def revalidate() -> Principal:
            raise ToolError("principal_changed", 409)

        session = await build_chat_tool_session(
            service,
            owner,
            principal=principal,
            correlation_id=uuid4(),
            job_id=uuid4(),
            revalidate_principal=revalidate,
        )
        assert session is not None
        denied_result = await session.execute(
            LLMToolCall(
                id="call-deny",
                name=tool_alias("server.write"),
                arguments="{}",
            ),
            request_id=uuid4(),
        )
        assert '"code":"immutable_deny"' in denied_result
        scope_result = await session.execute(
            LLMToolCall(
                id="call-scope",
                name=tool_alias("fixture"),
                arguments='{"resource_id":"other","value":"x"}',
            ),
            request_id=uuid4(),
        )
        assert '"code":"resource_scope_denied"' in scope_result
        reval_result = await session.execute(
            LLMToolCall(
                id="call-reval",
                name=tool_alias("fixture"),
                arguments='{"value":"x"}',
            ),
            request_id=uuid4(),
        )
        assert '"code":"principal_changed"' in reval_result
        assert invoked == []

        events = _tool_events(sink)
        denied = [event for event in events if event.event == TOOL_CALL_DENIED_EVENT]
        assert {event.fields["tool_call_id"] for event in denied} == {
            "call-deny",
            "call-scope",
            "call-reval",
        }
        reasons = {
            event.fields["tool_call_id"]: event.reason for event in denied
        }
        assert reasons == {
            "call-deny": "immutable_deny",
            "call-scope": "resource_scope_denied",
            "call-reval": "principal_changed",
        }
        assert not [
            event
            for event in events
            if event.event
            in {TOOL_CALL_CLAIMED_EVENT, TOOL_CALL_FINISHED_EVENT}
        ]
        summaries = [
            event for event in events if event.event == TOOL_CALL_SUMMARY_EVENT
        ]
        assert len(summaries) == 3
        assert all(event.fields["outcome"] == "denied" for event in summaries)

    asyncio.run(exercise())


def test_tool_error_result_maps_to_failed_outcome_without_changing_audit(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()
        tool_store = MemoryToolStore()

        async def invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            return {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": "synthetic-tool-error-content-519",
                    }
                ],
            }

        tool = RegisteredTool(
            ToolDefinition(
                tool_id="fixture",
                effect=Effect.TASK_READ,
                argument_type=_ValueArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            invoke,
        )
        service = ToolService(tool_store, ToolRegistry([tool]))
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
            result_allowlists={"fixture": {"isError", "content"}},
        )
        assert session is not None
        content = await session.execute(
            LLMToolCall(
                id="call-failed",
                name=tool_alias("fixture"),
                arguments='{"value":"x"}',
            ),
            request_id=uuid4(),
        )
        assert '"status":"succeeded"' in content
        assert [audit.event for audit in tool_store.audit] == [
            "proposed",
            "claimed",
            "succeeded",
        ]

        events = _tool_events(sink)
        finished = next(
            event for event in events if event.event == TOOL_CALL_FINISHED_EVENT
        )
        assert finished.outcome == "failed"
        assert finished.reason == "tool_result_error"
        summary = next(
            event for event in events if event.event == TOOL_CALL_SUMMARY_EVENT
        )
        assert summary.fields["outcome"] == "failed"
        assert summary.fields["is_error"] is True
        tool_text = "\n".join(event.to_json() for event in events)
        assert "synthetic-tool-error-content-519" not in tool_text

    asyncio.run(exercise())


def test_claim_commits_before_dispatch_and_events_follow_lifecycle_order(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()
        tool_store = MemoryToolStore()
        observed: list[tuple[list[str], str]] = []

        async def invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            observed.append(
                (
                    [audit.event for audit in tool_store.audit],
                    next(iter(tool_store.calls.values())).status,
                )
            )
            return {"ok": True}

        tool = RegisteredTool(
            ToolDefinition(
                tool_id="fixture",
                effect=Effect.TASK_READ,
                argument_type=_ValueArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            invoke,
        )
        service = ToolService(tool_store, ToolRegistry([tool]))
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
            result_allowlists={"fixture": {"ok"}},
        )
        assert session is not None
        await session.execute(
            LLMToolCall(
                id="call-claim",
                name=tool_alias("fixture"),
                arguments='{"value":"x"}',
            ),
            request_id=uuid4(),
        )

        assert observed == [(["proposed", "claimed"], "running")]
        assert [audit.event for audit in tool_store.audit] == [
            "proposed",
            "claimed",
            "succeeded",
        ]

        names = [event.event for event in _tool_events(sink)]
        assert names.index(TOOL_CALL_PROPOSED_EVENT) < names.index(
            TOOL_CALL_CLAIMED_EVENT
        )
        assert names.index(TOOL_CALL_CLAIMED_EVENT) < names.index(
            TOOL_CALL_FINISHED_EVENT
        )
        assert names.index(TOOL_CALL_FINISHED_EVENT) < names.index(
            TOOL_CALL_SUMMARY_EVENT
        )

    asyncio.run(exercise())


def _read_tool(
    invoke,
    *,
    tool_id: str = "fixture",
    effect: Effect = Effect.TASK_READ,
) -> RegisteredTool:
    return RegisteredTool(
        ToolDefinition(
            tool_id=tool_id,
            effect=effect,
            argument_type=_ValueArguments,
            roles=frozenset({"owner"}),
            resources=frozenset({"tasks" if effect is Effect.TASK_READ else "server"}),
        ),
        invoke,
    )


def test_invalid_result_is_unknown_with_invalid_result_reason(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()
        calls: list[bool] = []

        async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, JsonValue]:
            del arguments, trace
            calls.append(True)
            raise ToolOutputInvalid()

        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry([_read_tool(invoke)]))
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        content = await session.execute(
            LLMToolCall(
                id="call-invalid",
                name=tool_alias("fixture"),
                arguments='{"value":"synthetic-argument-272"}',
            ),
            request_id=uuid4(),
        )
        assert '"code":"tool_output_invalid"' in content
        assert '"outcome":"unknown"' in content
        assert calls == [True]
        assert [audit.event for audit in store.audit] == [
            "proposed",
            "claimed",
            "unknown",
        ]
        assert store.audit[-1].code == "tool_output_invalid"

        events = _tool_events(sink)
        finished = [
            event for event in events if event.event == TOOL_CALL_FINISHED_EVENT
        ]
        assert len(finished) == 1
        assert finished[0].outcome == "unknown"
        assert finished[0].reason == "tool_output_invalid"
        assert finished[0].fields["unknown_reason"] == "invalid_result"
        assert isinstance(finished[0].fields["validation_duration_ms"], int)
        assert isinstance(finished[0].fields["execution_duration_ms"], int)
        summary = next(
            event for event in events if event.event == TOOL_CALL_SUMMARY_EVENT
        )
        assert summary.fields["outcome"] == "unknown"
        assert isinstance(summary.fields["validation_duration_ms"], int)
        assert isinstance(summary.fields["execution_duration_ms"], int)
        assert "synthetic-argument-272" not in "\n".join(
            event.to_json() for event in events
        )

    asyncio.run(exercise())


def test_post_dispatch_cancellation_is_unknown_with_cancelled_reason(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()
        calls: list[bool] = []

        async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, JsonValue]:
            del arguments, trace
            calls.append(True)
            raise asyncio.CancelledError

        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry([_read_tool(invoke)]))
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        with pytest.raises(asyncio.CancelledError):
            await session.execute(
                LLMToolCall(
                    id="call-cancel",
                    name=tool_alias("fixture"),
                    arguments='{"value":"synthetic-argument-272"}',
                ),
                request_id=uuid4(),
            )
        assert calls == [True]
        assert [audit.event for audit in store.audit] == [
            "proposed",
            "claimed",
            "unknown",
        ]
        assert store.audit[-1].code == "execution_cancelled"

        events = _tool_events(sink)
        finished = [
            event for event in events if event.event == TOOL_CALL_FINISHED_EVENT
        ]
        assert len(finished) == 1
        assert finished[0].outcome == "unknown"
        assert finished[0].reason == "execution_cancelled"
        assert finished[0].fields["unknown_reason"] == "cancelled"
        assert isinstance(finished[0].fields["validation_duration_ms"], int)
        assert isinstance(finished[0].fields["execution_duration_ms"], int)

        second = await session.execute(
            LLMToolCall(
                id="call-cancel",
                name=tool_alias("fixture"),
                arguments='{"value":"synthetic-argument-272"}',
            ),
            request_id=uuid4(),
        )
        assert '"code":"tool_outcome_unknown"' in second
        assert calls == [True]

    asyncio.run(exercise())


class _FailFinishAuditStore(MemoryToolStore):
    def __init__(self) -> None:
        super().__init__()
        self._transactions = 0

    @asynccontextmanager
    async def transaction(self, call_id, owner_id):
        self._transactions += 1
        if self._transactions >= 2:
            raise ToolUnavailable
        async with super().transaction(call_id, owner_id) as tx:
            yield tx


class _FailClaimStore(MemoryToolStore):
    @asynccontextmanager
    async def transaction(self, call_id, owner_id):
        del call_id, owner_id
        raise ToolUnavailable
        yield  # pragma: no cover


class _FailRecordStore(MemoryToolStore):
    async def record(self, audit) -> None:
        del audit
        raise ToolUnavailable


def test_result_and_audit_persistence_failure_is_distinct_and_never_reexecutes(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()
        calls: list[bool] = []

        async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, JsonValue]:
            del arguments, trace
            calls.append(True)
            return {"ok": True}

        store = _FailFinishAuditStore()
        service = ToolService(store, ToolRegistry([_read_tool(invoke)]))
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        content = await session.execute(
            LLMToolCall(
                id="call-audit-fail",
                name=tool_alias("fixture"),
                arguments='{"value":"synthetic-argument-272"}',
            ),
            request_id=uuid4(),
        )
        assert '"code":"tool_audit_unavailable"' in content
        assert '"outcome":"unknown"' in content
        assert calls == [True]
        assert [audit.event for audit in store.audit] == ["proposed", "claimed"]

        events = _tool_events(sink)
        finished = [
            event for event in events if event.event == TOOL_CALL_FINISHED_EVENT
        ]
        assert len(finished) == 1
        assert finished[0].outcome == "unknown"
        assert finished[0].reason == "tool_audit_unavailable"
        assert finished[0].fields["unknown_reason"] == "internal_error"
        audit_failed = [
            event for event in sink.events if event.event == "audit.write_failed"
        ]
        assert len(audit_failed) == 1
        assert audit_failed[0].component == "audit"
        assert audit_failed[0].fields["domain"] == "tool"
        assert audit_failed[0].fields["stage"] == "result"
        assert "synthetic-argument-272" not in audit_failed[0].to_json()

        second = await session.execute(
            LLMToolCall(
                id="call-audit-fail",
                name=tool_alias("fixture"),
                arguments='{"value":"synthetic-argument-272"}',
            ),
            request_id=uuid4(),
        )
        assert '"code":"tool_call_already_claimed"' in second
        assert calls == [True]

    asyncio.run(exercise())


def test_claim_persistence_failure_is_distinct_and_never_dispatches(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()
        calls: list[bool] = []

        async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, JsonValue]:
            del arguments, trace
            calls.append(True)
            return {"ok": True}

        store = _FailClaimStore()
        service = ToolService(store, ToolRegistry([_read_tool(invoke)]))
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        content = await session.execute(
            LLMToolCall(
                id="call-claim-fail",
                name=tool_alias("fixture"),
                arguments='{"value":"synthetic-argument-272"}',
            ),
            request_id=uuid4(),
        )
        assert '"code":"tool_claim_unavailable"' in content
        assert '"outcome":"unknown"' not in content
        assert calls == []
        assert [audit.event for audit in store.audit] == ["proposed"]

        events = _tool_events(sink)
        finished = [
            event for event in events if event.event == TOOL_CALL_FINISHED_EVENT
        ]
        assert len(finished) == 1
        assert finished[0].outcome == "failed"
        assert finished[0].reason == "tool_claim_unavailable"
        audit_failed = [
            event for event in sink.events if event.event == "audit.write_failed"
        ]
        assert len(audit_failed) == 1
        assert audit_failed[0].fields["stage"] == "claim"

    asyncio.run(exercise())


def test_denied_audit_failure_emits_safe_audit_write_failed(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()
        calls: list[bool] = []

        async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, JsonValue]:
            del arguments, trace
            calls.append(True)
            return {"ok": True}

        store = _FailRecordStore()
        service = ToolService(
            store,
            ToolRegistry(
                [
                    _read_tool(invoke),
                    _read_tool(
                        invoke,
                        tool_id="server.write",
                        effect=Effect.SERVER_WRITE,
                    ),
                ]
            ),
        )
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        content = await session.execute(
            LLMToolCall(
                id="call-denied-audit-fail",
                name=tool_alias("server.write"),
                arguments='{"value":"synthetic-argument-272"}',
            ),
            request_id=uuid4(),
        )
        assert '"code":"immutable_deny"' in content
        assert calls == []
        audit_failed = [
            event for event in sink.events if event.event == "audit.write_failed"
        ]
        assert len(audit_failed) == 1
        assert audit_failed[0].fields["domain"] == "tool"
        assert audit_failed[0].fields["denied"] is True
        assert audit_failed[0].fields["stage"] == "chat_tools"
        assert "synthetic-argument-272" not in audit_failed[0].to_json()

    asyncio.run(exercise())


def test_seam5_permission_filter_metadata_is_logged_without_untrusted_sentinels(
    tmp_path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    suffix = uuid4().hex
    reason_approved = f"FILTER-REASON-APPROVED-SEAM5-{suffix}"
    reason_denied = f"FILTER-REASON-DENIED-SEAM5-{suffix}"
    raw_argument = f"RAW-ARGUMENT-SEAM5-{suffix}"
    tool_description = f"TOOL-DESCRIPTION-SEAM5-{suffix}"
    conversation_text = f"CONVERSATION-TEXT-SEAM5-{suffix}"
    model_output = f"RAW-MODEL-OUTPUT-SEAM5-{suffix}"
    tool_result = f"TOOL-RESULT-SEAM5-{suffix}"

    async def run_turn(
        *,
        approved: bool,
        call_id: str,
        reason: str,
        filter_version: str,
    ):
        owner = uuid4()
        manager, transport = await _user_mcp_manager(
            owner,
            tools=[
                {
                    "name": "status",
                    "description": f"Read status. {tool_description}",
                }
            ],
            results={"status": {"state": "ok", "note": tool_result}},
        )
        permission_filter = _RecordingPermissionFilter(
            filter_version=filter_version,
            verdict=MCPPermissionVerdict(
                approved=approved,
                reason=reason,
                filter_version=filter_version,
            ),
        )
        service, tool_store = _service(owner, permission_filter=permission_filter)
        alias = tool_alias("monitoring.status")
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id=call_id,
                            name=alias,
                            arguments=json.dumps(
                                {"payload": {"target": raw_argument}}
                            ),
                        ),
                    )
                },
                {"deltas": (model_output,)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", conversation_text)])
        worker = _worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            service,
            manager,
            result_allowlists={"monitoring.status": {"state", "note"}},
        )
        with caplog.at_level(logging.INFO):
            assert await worker.tick() is True
        tool_messages = [
            message
            for message in provider.requests[1].messages
            if message.role == "tool"
        ]
        assert len(tool_messages) == 1
        return tool_messages[0].text, tool_store, transport

    async def exercise() -> None:
        approved_text, approved_store, approved_transport = await run_turn(
            approved=True,
            call_id="call-approved",
            reason=reason_approved,
            filter_version="v1:abcdef0123456789",
        )
        denied_text, denied_store, denied_transport = await run_turn(
            approved=False,
            call_id="call-denied",
            reason=reason_denied,
            filter_version="v1:0123456789abcdef",
        )

        assert approved_transport.calls == [
            ("status", {"payload": {"target": raw_argument}})
        ]
        assert denied_transport.calls == []
        assert reason_approved not in approved_text
        assert '"reason"' not in approved_text
        assert '"untrusted_data":true' in denied_text
        assert f'"reason":"{reason_denied}"' in denied_text
        assert len(denied_text.encode("utf-8")) <= MAX_TOOL_RESULT_BYTES

        events = _tool_events(sink)
        approved_events = [
            event
            for event in events
            if event.fields.get("tool_call_id") == "call-approved"
        ]
        denied_events = [
            event
            for event in events
            if event.fields.get("tool_call_id") == "call-denied"
        ]
        approved_claimed = next(
            event for event in approved_events if event.event == TOOL_CALL_CLAIMED_EVENT
        )
        approved_finished = next(
            event for event in approved_events if event.event == TOOL_CALL_FINISHED_EVENT
        )
        approved_summary = next(
            event for event in approved_events if event.event == TOOL_CALL_SUMMARY_EVENT
        )
        for event in (approved_claimed, approved_finished, approved_summary):
            assert event.fields["permission_filter_verdict"] == "approved"
            assert event.fields["filter_version"] == "v1:abcdef0123456789"
            latency = event.fields["filter_latency_ms"]
            assert isinstance(latency, int)
            assert latency >= 0
        assert approved_finished.outcome == "succeeded"
        assert approved_summary.fields["outcome"] == "succeeded"

        denied_denied = next(
            event for event in denied_events if event.event == TOOL_CALL_DENIED_EVENT
        )
        denied_summary = next(
            event for event in denied_events if event.event == TOOL_CALL_SUMMARY_EVENT
        )
        for event in (denied_denied, denied_summary):
            assert event.fields["permission_filter_verdict"] == "denied"
            assert event.fields["filter_version"] == "v1:0123456789abcdef"
            latency = event.fields["filter_latency_ms"]
            assert isinstance(latency, int)
            assert latency >= 0
        assert denied_denied.reason == "permission_filter_denied"
        assert denied_summary.fields["outcome"] == "denied"
        assert denied_summary.fields["reason"] == "permission_filter_denied"
        assert not [
            event
            for event in denied_events
            if event.event in {TOOL_CALL_CLAIMED_EVENT, TOOL_CALL_FINISHED_EVENT}
        ]

        approved_audits = approved_store.audit
        assert [audit.event for audit in approved_audits] == [
            "proposed",
            "claimed",
            "succeeded",
        ]
        approved_metadata = approved_audits[0].metadata
        assert approved_metadata is not None
        approved_filter = approved_metadata["permission_filter"]
        assert isinstance(approved_filter, dict)
        assert approved_filter["code"] == "allowed"
        assert approved_filter["verdict"] == "approved"
        assert approved_filter["filter_version"] == "v1:abcdef0123456789"
        assert isinstance(approved_filter["latency_ms"], int)

        denied_audits = denied_store.audit
        assert [audit.event for audit in denied_audits] == ["denied"]
        assert denied_audits[0].code == "permission_filter_denied"
        denied_metadata = denied_audits[0].metadata
        assert denied_metadata is not None
        denied_filter = denied_metadata["permission_filter"]
        assert isinstance(denied_filter, dict)
        assert denied_filter["code"] == "permission_filter_denied"
        assert denied_filter["verdict"] == "denied"
        assert denied_filter["filter_version"] == "v1:0123456789abcdef"
        assert isinstance(denied_filter["latency_ms"], int)

        event_text = "\n".join(event.to_json() for event in sink.events)
        console_text = stream.getvalue()
        log_text = caplog.text
        audit_text = "\n".join(
            audit.model_dump_json() for audit in (*approved_audits, *denied_audits)
        )
        for sentinel in (
            reason_approved,
            reason_denied,
            raw_argument,
            tool_description,
            conversation_text,
            model_output,
            tool_result,
        ):
            assert sentinel not in event_text
            assert sentinel not in console_text
            assert sentinel not in log_text
            assert sentinel not in audit_text

    asyncio.run(exercise())
