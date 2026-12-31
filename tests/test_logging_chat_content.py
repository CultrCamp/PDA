"""FR-23 chat content capture integration (LOG-25, spec §6/§8/§10).

Covers routing of the full user request and the unfiltered raw LLM response
exclusively to the isolated content sink, the FR-23 contract regardless of
detailed message toggles, ephemeral non-persistence, partial streaming failure
capture, and dedup with the ``log_raw_model_jsonc`` hook.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api import server as server_module
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.content import (
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentCategory,
)
from pda_logging.content_sink import ContentFileSink
from pda_logging.context import clear_trace
from pda_logging.testing import MemoryCaptureSink
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.postgres import PostgresChat
from pda_providers.llm import LLMProvider, LLMRateLimited
from pda_providers.mock_llm import MockLLMProvider
from pda_worker.chat import ChatWorker
from test_chat_worker import _FakeStore, _running_claim

_USER_REQUEST = "USER_RAW_REQUEST_527\nsecond line"
_RAW_RESPONSE = (
    "// raw JSONC comment preserved verbatim\n"
    '{ "version": 1, "chat": "FILTERED_CHAT_527", '
    '"voice": "FILTERED_VOICE_527", '
    '"parts": [{"type":"text","text":"FILTERED_CHAT_527"}] }'
)
_SYSTEM_PROMPT = "SYSTEM_PROMPT_SECRET_527"
_HISTORY_SECRET = "CONVERSATION_HISTORY_SECRET_527"
_PERSONALITY_SECRET = "PERSONALITY_SECRET_527"


class _RecordingContentSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        self.records.append(dict(record))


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


def _operational_text(
    sink: MemoryCaptureSink,
    stream: io.StringIO,
    caplog: pytest.LogCaptureFixture,
) -> str:
    return (
        json.dumps(sink.dicts, ensure_ascii=False)
        + stream.getvalue()
        + caplog.text
    )


def _worker(
    tmp_path: Path,
    store: _FakeStore,
    provider: object,
    owner: Any,
    *,
    content_policy: ContentCapturePolicy | None = None,
    content_sink: Any = None,
) -> ChatWorker:
    gateway = LLMGateway(
        cast(LLMProvider, provider),
        slot_store=LLMSlotStore.initialize(
            tmp_path / f"content-slot-{uuid4()}",
            subscription_id=owner,
        ),
        timeout_seconds=2,
    )
    return ChatWorker(
        cast(PostgresChat, store),
        MainAgent(gateway, "mock-text"),
        owner,
        content_policy=content_policy,
        content_sink=content_sink,
    )


def _provider() -> MockLLMProvider:
    return MockLLMProvider(
        model="mock-text",
        deltas=(_RAW_RESPONSE[:20], _RAW_RESPONSE[20:]),
    )


def _claim() -> Any:
    return replace(
        _running_claim(),
        system_prompt=_SYSTEM_PROMPT,
        personality_expression=_PERSONALITY_SECRET,
    )


def _store(claim: Any) -> _FakeStore:
    return _FakeStore(
        claim_result=claim,
        history=[
            ("user", "EARLIER_USER_527"),
            ("assistant", _HISTORY_SECRET),
            ("user", _USER_REQUEST),
        ],
    )


def test_chat_logging_false_captures_nothing(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    content_sink = _RecordingContentSink()
    policy = ContentCapturePolicy(ContentCaptureConfig(), content_sink)
    claim = _claim()
    store = _store(claim)
    worker = _worker(
        tmp_path,
        store,
        _provider(),
        uuid4(),
        content_policy=policy,
    )

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(worker.tick()) is True

    assert content_sink.records == []
    operational = _operational_text(sink, stream, caplog)
    for sentinel in (
        _USER_REQUEST,
        _RAW_RESPONSE,
        "FILTERED_CHAT_527",
        _SYSTEM_PROMPT,
        _HISTORY_SECRET,
    ):
        assert sentinel not in operational


def test_chat_logging_captures_verbatim_only_to_isolated_content_file_sink(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    content_path = tmp_path / "content.log"
    file_sink = ContentFileSink(content_path)
    policy = ContentCapturePolicy(
        ContentCaptureConfig(chat_logging=True),
        file_sink,
    )
    claim = _claim()
    store = _store(claim)
    worker = _worker(
        tmp_path,
        store,
        _provider(),
        uuid4(),
        content_policy=policy,
    )
    try:
        with caplog.at_level(logging.DEBUG):
            assert asyncio.run(worker.tick()) is True
        assert file_sink.close(timeout=2.0) is True
    finally:
        file_sink.close(timeout=2.0)

    records = [
        json.loads(line)
        for line in content_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(records) == 1
    record = records[0]
    assert record["content"] is True
    assert record["category"] == ContentCategory.CHAT_LOGGING.value
    assert record["user_message"] == _USER_REQUEST
    assert record["assistant_response"] == _RAW_RESPONSE
    assert record["status"] == "completed"
    assert record["trace"]["turn_id"] == str(claim.turn.id)
    assert record["trace"]["request_id"] == str(claim.request_id)
    serialized = json.dumps(record, ensure_ascii=False)
    assert _SYSTEM_PROMPT not in serialized
    assert _HISTORY_SECRET not in serialized
    assert _PERSONALITY_SECRET not in serialized
    assert "EARLIER_USER_527" not in serialized

    operational = _operational_text(sink, stream, caplog)
    for sentinel in (
        _USER_REQUEST,
        _RAW_RESPONSE,
        "FILTERED_CHAT_527",
        _SYSTEM_PROMPT,
        _HISTORY_SECRET,
        _PERSONALITY_SECRET,
    ):
        assert sentinel not in operational


@pytest.mark.parametrize(
    ("log_user_messages", "log_assistant_responses"),
    [(False, False), (True, False), (False, True), (True, True)],
)
def test_fr23_contract_holds_regardless_of_detail_toggles(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
    log_user_messages: bool,
    log_assistant_responses: bool,
) -> None:
    sink, stream = capture
    content_sink = _RecordingContentSink()
    policy = ContentCapturePolicy(
        ContentCaptureConfig(
            chat_logging=True,
            log_user_messages=log_user_messages,
            log_assistant_responses=log_assistant_responses,
        ),
        content_sink,
    )
    claim = _claim()
    store = _store(claim)
    worker = _worker(
        tmp_path,
        store,
        _provider(),
        uuid4(),
        content_policy=policy,
    )

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(worker.tick()) is True

    chat_records = [
        record
        for record in content_sink.records
        if record["category"] == ContentCategory.CHAT_LOGGING.value
    ]
    assert len(chat_records) == 1
    assert chat_records[0]["user_message"] == _USER_REQUEST
    assert chat_records[0]["assistant_response"] == _RAW_RESPONSE
    operational = _operational_text(sink, stream, caplog)
    assert _USER_REQUEST not in operational
    assert _RAW_RESPONSE not in operational


@pytest.mark.parametrize("flag", ["ephemeral", "temporary"])
def test_ephemeral_turns_persist_zero_content_records(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
    flag: str,
) -> None:
    sink, stream = capture
    content_sink = _RecordingContentSink()
    policy = ContentCapturePolicy(
        ContentCaptureConfig(
            chat_logging=True,
            log_user_messages=True,
            log_assistant_responses=True,
            log_tool_io=True,
            tool_io_scope="both",
            log_raw_model_jsonc=True,
            log_stream_frames=True,
            log_network_metadata=True,
        ),
        content_sink,
    )
    claim = replace(_claim(), **{flag: True})
    store = _store(claim)
    worker = _worker(
        tmp_path,
        store,
        _provider(),
        uuid4(),
        content_policy=policy,
    )

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(worker.tick()) is True

    assert content_sink.records == []
    operational = _operational_text(sink, stream, caplog)
    for sentinel in (_USER_REQUEST, _RAW_RESPONSE, "FILTERED_CHAT_527"):
        assert sentinel not in operational


def test_streaming_partial_failure_records_only_received_text_and_failed_status(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    content_sink = _RecordingContentSink()
    policy = ContentCapturePolicy(
        ContentCaptureConfig(chat_logging=True),
        content_sink,
    )
    claim = _claim()
    store = _store(claim)
    provider = MockLLMProvider(
        model="mock-text",
        deltas=("partial ", "reply"),
        failure=LLMRateLimited,
    )
    worker = _worker(
        tmp_path,
        store,
        provider,
        uuid4(),
        content_policy=policy,
    )

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(worker.tick()) is True

    assert store.finished == [("chat.failed", None, "rate_limited")]
    assert len(content_sink.records) == 1
    record = content_sink.records[0]
    assert record["category"] == ContentCategory.CHAT_LOGGING.value
    assert record["user_message"] == _USER_REQUEST
    assert record["assistant_response"] == "partial reply"
    assert record["status"] == "failed"
    assert record["reason"] == "rate_limited"
    assert "completed" not in record["assistant_response"]
    operational = _operational_text(sink, stream, caplog)
    assert "partial reply" not in operational
    assert _USER_REQUEST not in operational


def test_chat_logging_and_raw_model_jsonc_do_not_duplicate_raw_response(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    content_sink = _RecordingContentSink()
    policy = ContentCapturePolicy(
        ContentCaptureConfig(
            chat_logging=True,
            log_raw_model_jsonc=True,
        ),
        content_sink,
    )
    claim = _claim()
    store = _store(claim)
    worker = _worker(
        tmp_path,
        store,
        _provider(),
        uuid4(),
        content_policy=policy,
    )

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(worker.tick()) is True

    containing_raw = [
        record
        for record in content_sink.records
        if record.get("assistant_response") == _RAW_RESPONSE
        or record.get("raw_model_jsonc") == _RAW_RESPONSE
    ]
    assert len(containing_raw) == 1
    assert containing_raw[0]["category"] == ContentCategory.CHAT_LOGGING.value
    assert containing_raw[0]["assistant_response"] == _RAW_RESPONSE
    assert containing_raw[0]["user_message"] == _USER_REQUEST
    operational = _operational_text(sink, stream, caplog)
    assert _RAW_RESPONSE not in operational
    assert _USER_REQUEST not in operational


def test_log_raw_model_jsonc_alone_captures_raw_jsonc_once(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    content_sink = _RecordingContentSink()
    policy = ContentCapturePolicy(
        ContentCaptureConfig(log_raw_model_jsonc=True),
        content_sink,
    )
    claim = _claim()
    store = _store(claim)
    worker = _worker(
        tmp_path,
        store,
        _provider(),
        uuid4(),
        content_policy=policy,
    )

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(worker.tick()) is True

    assert len(content_sink.records) == 1
    record = content_sink.records[0]
    assert record["category"] == ContentCategory.RAW_MODEL_JSONC.value
    assert record["raw_model_jsonc"] == _RAW_RESPONSE
    operational = _operational_text(sink, stream, caplog)
    assert _RAW_RESPONSE not in operational


def _server_config(tmp_path: Path, *, chat_logging: bool) -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
            "logging": {
                "chat_logging": chat_logging,
                "content_file": str(tmp_path / "content.log"),
            },
        }
    )


def test_production_boot_wiring_creates_content_sink_only_when_enabled(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    enabled_config = _server_config(tmp_path, chat_logging=True)
    policy, content_sink = server_module.build_content_capture(enabled_config)
    assert content_sink is not None
    content_path = tmp_path / "content.log"
    claim = _claim()
    store = _store(claim)
    worker = _worker(
        tmp_path,
        store,
        _provider(),
        uuid4(),
        content_policy=policy,
    )
    try:
        with caplog.at_level(logging.DEBUG):
            assert asyncio.run(worker.tick()) is True
        assert content_sink.close(timeout=2.0) is True
    finally:
        content_sink.close(timeout=2.0)

    records = [
        json.loads(line)
        for line in content_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(records) == 1
    assert records[0]["category"] == ContentCategory.CHAT_LOGGING.value
    assert records[0]["user_message"] == _USER_REQUEST
    assert records[0]["assistant_response"] == _RAW_RESPONSE
    operational = _operational_text(sink, stream, caplog)
    for sentinel in (
        _USER_REQUEST,
        _RAW_RESPONSE,
        _SYSTEM_PROMPT,
        _HISTORY_SECRET,
        _PERSONALITY_SECRET,
    ):
        assert sentinel not in operational

    disabled_dir = tmp_path / "disabled"
    disabled_dir.mkdir()
    disabled_config = _server_config(disabled_dir, chat_logging=False)
    disabled_policy, disabled_sink = server_module.build_content_capture(
        disabled_config
    )
    assert disabled_sink is None
    assert disabled_policy.content_sink is None
    assert disabled_policy.config.resolve_content_file() is None
    assert not (disabled_dir / "content.log").exists()


def test_long_multiline_request_and_response_are_stored_untruncated(
    tmp_path: Path,
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    long_request = json.dumps(
        {
            "request": "LONG_REQUEST_527",
            "lines": [f"line-{index:04d}-" + "r" * 80 for index in range(130)],
        },
        ensure_ascii=False,
        indent=2,
    )
    long_response = json.dumps(
        {
            "version": 1,
            "chat": "LONG_RESPONSE_527\n" + "c" * 9500,
            "voice": "v" * 400,
            "parts": [{"type": "text", "text": "LONG_PART_527"}],
        },
        ensure_ascii=False,
        indent=2,
    )
    assert len(long_request) > 10_000 and "\n" in long_request
    assert len(long_response) > 10_000 and "\n" in long_response
    assert len(long_response) < 16_000

    content_sink = _RecordingContentSink()
    policy = ContentCapturePolicy(
        ContentCaptureConfig(chat_logging=True),
        content_sink,
    )
    claim = _claim()
    store = _FakeStore(claim_result=claim, history=[("user", long_request)])
    provider = MockLLMProvider(
        model="mock-text",
        deltas=(long_response[:7000], long_response[7000:]),
    )
    worker = _worker(
        tmp_path,
        store,
        provider,
        uuid4(),
        content_policy=policy,
    )

    with caplog.at_level(logging.DEBUG):
        assert asyncio.run(worker.tick()) is True

    assert len(content_sink.records) == 1
    record = content_sink.records[0]
    assert record["user_message"] == long_request
    assert record["assistant_response"] == long_response
    operational = _operational_text(sink, stream, caplog)
    for sentinel in (
        "LONG_REQUEST_527",
        "LONG_RESPONSE_527",
        "LONG_PART_527",
    ):
        assert sentinel not in operational
