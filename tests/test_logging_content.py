"""Tests for the independent content-capture policy and toggles (LOG-08)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, dataclass
from pathlib import Path
from typing import Any, Literal, cast

import pytest

from pda_logging.content import (
    CONTENT_SINK_FAILED_EVENT,
    CONTENT_SINK_FAILED_REASON,
    CONTENT_SINK_UNAVAILABLE_REASON,
    EXCLUDED_CONTENT_FIELDS,
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentCategory,
    ContentSinkProtocol,
)
from pda_logging.redaction import SAFE_ERROR_CODES

ToolScope = Literal["off", "args", "result", "both"]


class MemoryContentSink:
    """Thread-safe in-memory content sink for tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        with self._lock:
            self.records.append(dict(record))


class FailingContentSink:
    """Content sink that always fails and counts write attempts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls = 0

    def write_content(self, record: Mapping[str, Any]) -> None:
        with self._lock:
            self.calls += 1
        raise RuntimeError("synthetic content sink failure")


class FlakyContentSink:
    """Content sink that fails a fixed number of times before succeeding."""

    def __init__(self, failures: int = 1) -> None:
        self._lock = threading.Lock()
        self.remaining_failures = failures
        self.calls = 0
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        with self._lock:
            self.calls += 1
            if self.remaining_failures > 0:
                self.remaining_failures -= 1
                raise RuntimeError("synthetic flaky content sink failure")
            self.records.append(dict(record))


@dataclass
class _SyntheticDataclassPayload:
    user_message: str
    system_prompt: str
    api_key: str


class _ToDictPayload:
    def __init__(self) -> None:
        self.api_key = "synthetic-to-dict-api-key"

    def to_dict(self) -> Mapping[str, Any]:
        return {
            "user_message": "synthetic to_dict request",
            "system_prompt": "synthetic to_dict prompt",
            "secret": "synthetic-to-dict-secret",
        }


class _ModelDumpPayload:
    def model_dump(self) -> Mapping[str, Any]:
        return {
            "user_message": "synthetic model_dump request",
            "token": "synthetic-model-dump-token",
        }


class _OpaquePayload:
    def __init__(self) -> None:
        self.api_key = "synthetic-opaque-api-key"
        self.system_prompt = "synthetic opaque prompt"


class _BrokenToDictPayload:
    def to_dict(self) -> Mapping[str, Any]:
        raise RuntimeError("synthetic broken to_dict")


class _BrokenTrace:
    def to_dict(self) -> Mapping[str, Any]:
        raise RuntimeError("synthetic broken trace to_dict")


class OperationalRecorder:
    """Records operational emit calls made by the policy."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def __call__(self, component: str, event: str, **kwargs: Any) -> None:
        with self._lock:
            self.calls.append(
                {"component": component, "event": event, **kwargs}
            )


def test_content_category_values() -> None:
    assert [category.value for category in ContentCategory] == [
        "chat_logging",
        "user_message",
        "assistant_response",
        "tool_args",
        "tool_result",
        "raw_model_jsonc",
        "stream_frame",
        "network_metadata",
    ]


def test_content_capture_config_defaults_are_all_off() -> None:
    config = ContentCaptureConfig()

    assert config.chat_logging is False
    assert config.log_user_messages is False
    assert config.log_assistant_responses is False
    assert config.log_tool_io is False
    assert config.tool_io_scope == "off"
    assert config.log_raw_model_jsonc is False
    assert config.log_stream_frames is False
    assert config.log_network_metadata is False
    assert config.content_file is None
    assert config.operational_log_file is None
    assert config.any_enabled() is False
    assert config.resolve_content_file() is None


def test_content_capture_config_is_frozen() -> None:
    config = ContentCaptureConfig()

    with pytest.raises(FrozenInstanceError):
        config.__setattr__("chat_logging", True)


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (
            ContentCaptureConfig(chat_logging=True),
            ContentCategory.CHAT_LOGGING,
        ),
        (
            ContentCaptureConfig(log_user_messages=True),
            ContentCategory.USER_MESSAGE,
        ),
        (
            ContentCaptureConfig(log_assistant_responses=True),
            ContentCategory.ASSISTANT_RESPONSE,
        ),
        (
            ContentCaptureConfig(log_raw_model_jsonc=True),
            ContentCategory.RAW_MODEL_JSONC,
        ),
        (
            ContentCaptureConfig(log_stream_frames=True),
            ContentCategory.STREAM_FRAME,
        ),
        (
            ContentCaptureConfig(log_network_metadata=True),
            ContentCategory.NETWORK_METADATA,
        ),
    ],
)
def test_content_toggles_are_independent(
    config: ContentCaptureConfig,
    expected: ContentCategory,
) -> None:
    policy = ContentCapturePolicy(config)

    assert config.any_enabled() is True
    for category in ContentCategory:
        assert policy.is_allowed(category) is (category is expected)


def test_log_tool_io_without_scope_does_not_enable_tool_categories() -> None:
    config = ContentCaptureConfig(log_tool_io=True)
    policy = ContentCapturePolicy(config)

    assert config.any_enabled() is True
    assert policy.is_allowed(ContentCategory.TOOL_ARGS) is False
    assert policy.is_allowed(ContentCategory.TOOL_RESULT) is False
    for category in ContentCategory:
        if category not in (
            ContentCategory.TOOL_ARGS,
            ContentCategory.TOOL_RESULT,
        ):
            assert policy.is_allowed(category) is False


@pytest.mark.parametrize(
    ("scope", "args_allowed", "result_allowed"),
    [
        ("off", False, False),
        ("args", True, False),
        ("result", False, True),
        ("both", True, True),
    ],
)
def test_tool_io_scope_has_effect_only_when_log_tool_io_is_enabled(
    scope: ToolScope,
    args_allowed: bool,
    result_allowed: bool,
) -> None:
    scope_only = ContentCaptureConfig(tool_io_scope=scope)
    scope_only_policy = ContentCapturePolicy(scope_only)
    assert scope_only.any_enabled() is False
    assert scope_only_policy.is_allowed(ContentCategory.TOOL_ARGS) is False
    assert scope_only_policy.is_allowed(ContentCategory.TOOL_RESULT) is False

    with_io = ContentCaptureConfig(log_tool_io=True, tool_io_scope=scope)
    with_io_policy = ContentCapturePolicy(with_io)
    assert with_io.any_enabled() is True
    assert with_io_policy.is_allowed(ContentCategory.TOOL_ARGS) is args_allowed
    assert with_io_policy.is_allowed(ContentCategory.TOOL_RESULT) is result_allowed


def test_resolve_content_file_rules() -> None:
    explicit = ContentCaptureConfig(
        chat_logging=True,
        content_file="custom/content.log",
        operational_log_file="deploy/logs/server.log",
    )
    assert explicit.resolve_content_file() == Path("custom/content.log")

    derived = ContentCaptureConfig(
        chat_logging=True,
        operational_log_file="deploy/logs/server.log",
    )
    assert derived.resolve_content_file() == Path(
        "deploy/logs/server.log.content"
    )

    default = ContentCaptureConfig(chat_logging=True)
    assert default.resolve_content_file() == Path("./deploy/logs/content.log")

    disabled = ContentCaptureConfig(
        content_file="custom/content.log",
        operational_log_file="deploy/logs/server.log",
    )
    assert disabled.any_enabled() is False
    assert disabled.resolve_content_file() is None


def test_ephemeral_blocks_capture_even_with_all_toggles_on() -> None:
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
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    for category in ContentCategory:
        assert policy.is_allowed(category) is True
        assert policy.is_allowed(category, ephemeral=True) is False
        assert (
            policy.capture(
                category,
                {"raw": "synthetic ephemeral text"},
                ephemeral=True,
            )
            is False
        )

    assert sink.records == []
    assert policy.dropped_count == 0


def test_forbidden_fields_are_stripped_even_when_toggle_is_on() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    payload: dict[str, Any] = {
        "user_message": "synthetic user request",
        "assistant_response": "synthetic unfiltered response",
        "system_prompt": "synthetic system prompt",
        "conversation_history": ["synthetic history"],
        "auth_header": "Bearer synthetic",
        "Authorization": "Bearer synthetic",
        "cookie": "session=synthetic",
        "headers": {"Authorization": "Bearer synthetic"},
        "credentials": {"password": "synthetic"},
        "token": "synthetic-token",
        "secret": "synthetic-secret",
        "api_key": "synthetic-api-key",
        "apiKey": "synthetic-camel-key",
        "SystemPrompt": "synthetic-camel-prompt",
        "conversationHistory": ["synthetic-camel-history"],
        "nested": {
            "allowed": "keep me",
            "system_prompt": "synthetic nested prompt",
            "request_headers": {"cookie": "synthetic"},
            "access_token": "synthetic-access-token",
        },
        "items": [
            {"text": "keep list item", "secret": "synthetic-list-secret"},
        ],
    }

    assert policy.capture(ContentCategory.CHAT_LOGGING, payload) is True

    assert len(sink.records) == 1
    record = sink.records[0]
    assert record["content"] is True
    assert record["category"] == "chat_logging"
    assert record["user_message"] == "synthetic user request"
    assert record["assistant_response"] == "synthetic unfiltered response"
    assert record["nested"] == {"allowed": "keep me"}
    assert record["items"] == [{"text": "keep list item"}]

    for field in EXCLUDED_CONTENT_FIELDS:
        assert field not in record
    assert "apiKey" not in record
    assert "SystemPrompt" not in record
    assert "conversationHistory" not in record

    rendered = repr(record)
    assert "synthetic system prompt" not in rendered
    assert "synthetic nested prompt" not in rendered
    assert "synthetic history" not in rendered
    assert "synthetic-camel-history" not in rendered
    assert "synthetic-token" not in rendered
    assert "synthetic-secret" not in rendered
    assert "synthetic-api-key" not in rendered
    assert "synthetic-camel-key" not in rendered
    assert "synthetic-list-secret" not in rendered
    assert "Bearer synthetic" not in rendered
    assert "session=synthetic" not in rendered
    assert "synthetic-access-token" not in rendered


def test_capture_routes_only_to_content_sink_and_marks_content_true(
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = ContentCaptureConfig(
        chat_logging=True,
        log_raw_model_jsonc=True,
    )
    sink = MemoryContentSink()
    operational = OperationalRecorder()
    policy = ContentCapturePolicy(
        config,
        sink,
        operational_emit=operational,
    )

    with caplog.at_level(logging.DEBUG):
        assert (
            policy.capture(
                ContentCategory.CHAT_LOGGING,
                {
                    "user_message": "synthetic request",
                    "assistant_response": "synthetic response",
                },
                trace={"trace_id": "trace-test-0001", "request_id": "req-1"},
            )
            is True
        )

    assert len(sink.records) == 1
    record = sink.records[0]
    assert record["content"] is True
    assert record["category"] == "chat_logging"
    assert record["trace"] == {
        "trace_id": "trace-test-0001",
        "request_id": "req-1",
    }
    assert operational.calls == []
    assert caplog.records == []


def test_sink_failure_never_leaks_raw_content_to_operational_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = FailingContentSink()
    operational = OperationalRecorder()
    policy = ContentCapturePolicy(
        config,
        sink,
        operational_emit=operational,
    )
    raw_content = "SYNTHETIC_RAW_CONTENT_NEVER_IN_OPERATIONAL_LOGS"

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"user_message": raw_content},
        )
        is False
    )

    assert sink.calls == 1
    assert policy.dropped_count == 1
    assert len(operational.calls) == 1
    call = operational.calls[0]
    assert call["component"] == "logging"
    assert call["event"] == CONTENT_SINK_FAILED_EVENT
    assert call["reason"] in SAFE_ERROR_CODES
    assert call["reason"] == CONTENT_SINK_FAILED_REASON
    assert call["fields"] == {
        "reason": CONTENT_SINK_FAILED_REASON,
        "dropped_count": 1,
    }
    assert raw_content not in repr(call)
    assert "user_message" not in call["fields"]
    assert caplog.records == []


def test_sink_failure_default_operational_event_has_no_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = ContentCaptureConfig(chat_logging=True)
    policy = ContentCapturePolicy(config, FailingContentSink())
    raw_content = "SYNTHETIC_RAW_CONTENT_DEFAULT_OPERATIONAL_LOG"

    with caplog.at_level(logging.WARNING):
        assert (
            policy.capture(
                ContentCategory.CHAT_LOGGING,
                {"assistant_response": raw_content},
            )
            is False
        )

    assert policy.dropped_count == 1
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert CONTENT_SINK_FAILED_EVENT in message
    assert CONTENT_SINK_FAILED_REASON in message
    assert "dropped_count=1" in message
    assert raw_content not in message
    assert raw_content not in caplog.text


def test_missing_content_sink_counts_drop_without_operational_content() -> None:
    config = ContentCaptureConfig(log_user_messages=True)
    operational = OperationalRecorder()
    policy = ContentCapturePolicy(
        config,
        None,
        operational_emit=operational,
    )

    assert (
        policy.capture(
            ContentCategory.USER_MESSAGE,
            {"user_message": "synthetic raw text"},
        )
        is False
    )

    assert policy.dropped_count == 1
    assert len(operational.calls) == 1
    call = operational.calls[0]
    assert call["event"] == CONTENT_SINK_FAILED_EVENT
    assert call["reason"] == CONTENT_SINK_UNAVAILABLE_REASON
    assert call["fields"] == {
        "reason": CONTENT_SINK_UNAVAILABLE_REASON,
        "dropped_count": 1,
    }
    assert "synthetic raw text" not in repr(call)


def test_dropped_count_is_thread_safe() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = FailingContentSink()
    operational = OperationalRecorder()
    policy = ContentCapturePolicy(
        config,
        sink,
        operational_emit=operational,
    )

    def capture_one(index: int) -> bool:
        return policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"user_message": f"synthetic thread {index}"},
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(capture_one, range(32)))

    assert results == [False] * 32
    assert policy.dropped_count == 32
    assert sink.calls == 32
    assert len(operational.calls) == 32
    assert all(
        call["fields"]["dropped_count"] >= 1 for call in operational.calls
    )


def test_dedup_key_prevents_duplicate_storage_across_toggles() -> None:
    config = ContentCaptureConfig(
        chat_logging=True,
        log_raw_model_jsonc=True,
    )
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"assistant_response": "synthetic raw response"},
            dedup_key="raw-response-1",
        )
        is True
    )
    assert (
        policy.capture(
            ContentCategory.RAW_MODEL_JSONC,
            {"raw_model_jsonc": "synthetic raw response"},
            dedup_key="raw-response-1",
        )
        is False
    )
    assert len(sink.records) == 1
    assert sink.records[0]["category"] == "chat_logging"

    assert (
        policy.capture(
            ContentCategory.RAW_MODEL_JSONC,
            {"raw_model_jsonc": "synthetic raw response"},
            dedup_key="raw-response-2",
        )
        is True
    )
    assert len(sink.records) == 2


def test_dedup_key_is_not_claimed_when_category_is_not_allowed() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    assert (
        policy.capture(
            ContentCategory.RAW_MODEL_JSONC,
            {"raw_model_jsonc": "synthetic raw response"},
            dedup_key="raw-response-1",
        )
        is False
    )
    assert sink.records == []

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"assistant_response": "synthetic raw response"},
            dedup_key="raw-response-1",
        )
        is True
    )
    assert len(sink.records) == 1


def test_chat_logging_preserves_fr23_contract_without_detail_toggles() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    assert policy.is_allowed(ContentCategory.CHAT_LOGGING) is True
    assert policy.is_allowed(ContentCategory.USER_MESSAGE) is False
    assert policy.is_allowed(ContentCategory.ASSISTANT_RESPONSE) is False

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {
                "user_message": "synthetic user request",
                "assistant_response": "synthetic unfiltered response",
            },
        )
        is True
    )
    record = sink.records[0]
    assert record["user_message"] == "synthetic user request"
    assert record["assistant_response"] == "synthetic unfiltered response"


def test_trace_is_sanitized_before_storage() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"user_message": "synthetic request"},
            trace={
                "trace_id": "trace-test-0001",
                "authorization": "Bearer synthetic",
                "headers": {"Cookie": "synthetic"},
            },
        )
        is True
    )

    assert sink.records[0]["trace"] == {"trace_id": "trace-test-0001"}


def test_invalid_config_values_are_rejected() -> None:
    with pytest.raises(ValueError):
        ContentCaptureConfig(tool_io_scope=cast(Any, "all"))
    with pytest.raises(TypeError):
        ContentCaptureConfig(chat_logging=cast(Any, 1))
    with pytest.raises(TypeError):
        ContentCaptureConfig(content_file=cast(Any, 123))


def test_content_sink_protocol_is_structural() -> None:
    sink: ContentSinkProtocol = MemoryContentSink()
    assert callable(sink.write_content)


def test_dataclass_values_are_sanitized_and_excluded_fields_stripped() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    payload: dict[str, Any] = {
        "user_message": "synthetic top-level request",
        "metadata": _SyntheticDataclassPayload(
            user_message="synthetic nested request",
            system_prompt="synthetic dataclass prompt",
            api_key="synthetic-dataclass-key",
        ),
    }

    assert policy.capture(ContentCategory.CHAT_LOGGING, payload) is True

    record = sink.records[0]
    assert record["metadata"] == {
        "user_message": "synthetic nested request",
    }
    assert "system_prompt" not in record["metadata"]
    assert "api_key" not in record["metadata"]
    rendered = repr(record)
    assert "synthetic dataclass prompt" not in rendered
    assert "synthetic-dataclass-key" not in rendered


def test_to_dict_and_model_dump_objects_are_sanitized() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    payload: dict[str, Any] = {
        "to_dict_value": _ToDictPayload(),
        "model_dump_value": _ModelDumpPayload(),
    }

    assert policy.capture(ContentCategory.CHAT_LOGGING, payload) is True

    record = sink.records[0]
    assert record["to_dict_value"] == {
        "user_message": "synthetic to_dict request",
    }
    assert record["model_dump_value"] == {
        "user_message": "synthetic model_dump request",
    }
    rendered = repr(record)
    assert "synthetic to_dict prompt" not in rendered
    assert "synthetic-to-dict-secret" not in rendered
    assert "synthetic-to-dict-api-key" not in rendered
    assert "synthetic-model-dump-token" not in rendered


def test_opaque_objects_are_replaced_with_safe_placeholder() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    payload: dict[str, Any] = {
        "user_message": "synthetic request",
        "opaque": _OpaquePayload(),
        "broken": _BrokenToDictPayload(),
        "tags": {"alpha", "beta"},
        "frozen_tags": frozenset({"gamma"}),
    }

    assert policy.capture(ContentCategory.CHAT_LOGGING, payload) is True

    record = sink.records[0]
    assert record["opaque"] == "<redacted-object:OpaquePayload>"
    assert record["broken"] == "<redacted-object:BrokenToDictPayload>"
    assert sorted(record["tags"]) == ["alpha", "beta"]
    assert record["frozen_tags"] == ["gamma"]
    rendered = repr(record)
    assert "synthetic-opaque-api-key" not in rendered
    assert "synthetic opaque prompt" not in rendered


@pytest.mark.parametrize(
    "field",
    [
        "secret_key",
        "secretKey",
        "auth",
        "authData",
        "auth_data",
        "bearer",
        "jwt",
        "jwt_token",
        "oauth_bearer",
        "client_secret",
        "client_secret_key",
        "nested_auth",
    ],
)
def test_extended_sensitive_field_names_are_stripped(field: str) -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    policy = ContentCapturePolicy(config, sink)

    payload: dict[str, Any] = {
        "user_message": "synthetic request",
        "nested": {field: "SYNTHETIC_SENSITIVE_VALUE"},
        field: "SYNTHETIC_SENSITIVE_VALUE",
    }

    assert policy.capture(ContentCategory.CHAT_LOGGING, payload) is True

    record = sink.records[0]
    assert field not in record
    assert record["nested"] == {}
    assert "SYNTHETIC_SENSITIVE_VALUE" not in repr(record)


def test_dedup_key_is_released_after_sink_failure() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = FlakyContentSink(failures=1)
    operational = OperationalRecorder()
    policy = ContentCapturePolicy(
        config,
        sink,
        operational_emit=operational,
    )

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"user_message": "synthetic retry content"},
            dedup_key="retry-key-1",
        )
        is False
    )
    assert policy.dropped_count == 1
    assert len(operational.calls) == 1
    assert sink.records == []

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"user_message": "synthetic retry content"},
            dedup_key="retry-key-1",
        )
        is True
    )
    assert policy.dropped_count == 1
    assert len(sink.records) == 1
    assert sink.calls == 2
    assert len(operational.calls) == 1

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"user_message": "synthetic retry content"},
            dedup_key="retry-key-1",
        )
        is False
    )
    assert len(sink.records) == 1


def test_capture_never_raises_on_broken_trace() -> None:
    config = ContentCaptureConfig(chat_logging=True)
    sink = MemoryContentSink()
    operational = OperationalRecorder()
    policy = ContentCapturePolicy(
        config,
        sink,
        operational_emit=operational,
    )

    assert (
        policy.capture(
            ContentCategory.CHAT_LOGGING,
            {"user_message": "synthetic request"},
            trace=_BrokenTrace(),
        )
        is False
    )

    assert sink.records == []
    assert policy.dropped_count == 1
    assert len(operational.calls) == 1
    call = operational.calls[0]
    assert call["component"] == "logging"
    assert call["event"] == CONTENT_SINK_FAILED_EVENT
    assert call["reason"] == CONTENT_SINK_FAILED_REASON
    assert call["reason"] in SAFE_ERROR_CODES
    assert call["fields"] == {
        "reason": CONTENT_SINK_FAILED_REASON,
        "dropped_count": 1,
    }
    assert "synthetic request" not in repr(call)
