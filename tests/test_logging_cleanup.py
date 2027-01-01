"""Operational log cleanup regression tests (LOG-20, spec §8 and §17)."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.logging_middleware import (
    RequestLoggingMiddleware,
    restore_uvicorn_loggers,
)
from pda_api.main import create_app
from pda_logging import (
    LoggingRuntimeConfig,
    configure_logging,
    emit,
    shutdown_logging,
)
from pda_logging.content import (
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentCategory,
)
from pda_logging.context import clear_trace
from pda_logging.redaction import sanitize_traceback_text
from pda_logging.testing import MemoryCaptureSink
from pda_mcp.manager import MCPManager
from pda_mcp.model import IntegrationCreate, IntegrationKind
from pda_mcp.store import InMemoryIntegrationStore
from pda_notifications.proactive import ProactiveCategory
from pda_persistence.chat import ChatUnavailable
from pda_persistence.postgres import PostgresChat
from pda_providers.llm import LLMProvider
from pda_providers.mock_llm import MockLLMProvider
from pda_worker.chat import ChatWorker
from pda_worker.proactive import BriefingSourceCollector, ProactiveJobPayload
from test_chat_worker import _FakeStore, _running_claim

_RAW_TEXT = "SYNTHETIC_RAW_TEXT_509_ALPHA"
_RAW_TEXT_2 = "SYNTHETIC_RAW_TEXT_509_BETA"
_EXC_MESSAGE = "SYNTHETIC_EXCEPTION_MESSAGE_509_GAMMA"
_PATH_USER = "SYNTHETIC_USER_509_DELTA"
_POSIX_PATH = f"/home/{_PATH_USER}/private/secret.txt"
_WINDOWS_PATH = rf"C:\Users\{_PATH_USER}\AppData\Local\secret.txt"
_URL = "https://provider.example.invalid/v1/chat?token=SYNTHETIC_QUERY_509"
_HEADER = "Authorization: Bearer SYNTHETIC_HEADER_509"
_COOKIE = "Cookie: session=SYNTHETIC_COOKIE_509"
_SECRET_TOKEN = "sk-syntheticsecret509abcdefghij"
_RESULT_SHA256 = "0123456789abcdef" * 4
_GHP_TOKEN = "ghp_synthetic509tokenabcdefghij"
_JWT = (
    "eyJhbGciOiJIUzI1NiJ9."
    "eyJzdWIiOiJzeW50aGV0aWM1MDkifQ."
    "synthetic_signature_509"
)
_ARBITRARY_WORD = "syntheticexternalword"
_ARBITRARY_CAMEL_WORD = "SyntheticExternalWord"
_RAW_CHAT_REPLY = '{"unexpected": "SYNTHETIC_RAW_CHAT_REPLY_509"}'
_RAW_TEMPLATE = "<p>SYNTHETIC_TEMPLATE_509_EPSILON {{ state }}</p>"
_MCP_INPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"target": {"type": "string"}},
    "required": ["target"],
    "additionalProperties": False,
}
_MCP_OUTPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"state": {"type": "string"}},
    "required": ["state"],
}

_SENSITIVE_MARKERS = (
    _RAW_TEXT,
    _RAW_TEXT_2,
    _EXC_MESSAGE,
    _PATH_USER,
    "SYNTHETIC_QUERY_509",
    "SYNTHETIC_HEADER_509",
    "SYNTHETIC_COOKIE_509",
    _SECRET_TOKEN,
    _RESULT_SHA256,
    "provider.example.invalid",
)


@pytest.fixture(autouse=True)
def _isolated_logging() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    restore_uvicorn_loggers()
    clear_trace()


def _assert_no_markers(text: str) -> None:
    for marker in _SENSITIVE_MARKERS:
        assert marker not in text


def _configure() -> tuple[MemoryCaptureSink, io.StringIO]:
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(
            level="debug",
            stream=stream,
            extra_sinks=(sink,),
        )
    )
    return sink, stream


def _operational_text(
    sink: MemoryCaptureSink,
    stream: io.StringIO,
    *,
    component: str | None = None,
) -> str:
    events = sink.find(component=component) if component is not None else sink.events
    return "".join(event.to_json() for event in events) + stream.getvalue()


def test_operational_logs_redact_sensitive_values_across_levels() -> None:
    sink, stream = _configure()
    sensitive_message = (
        f"{_POSIX_PATH} {_WINDOWS_PATH} {_URL} {_HEADER} {_COOKIE} "
        f"{_SECRET_TOKEN} result_sha256={_RESULT_SHA256}"
    )
    for level, method in (
        ("info", "info"),
        ("warning", "warning"),
        ("error", "error"),
        ("debug", "debug"),
    ):
        logger = logging.getLogger(f"pda_cleanup.{level}")
        getattr(logger, method)(sensitive_message)

    # Raw text placed in forbidden structured fields must be dropped as well.
    for level in ("info", "warning", "error", "debug"):
        emit(
            "cleanup",
            f"cleanup.{level}",
            level=level,
            message="safe summary",
            fields={
                "prompt": _RAW_TEXT,
                "user_message": _RAW_TEXT_2,
                "raw_url": _URL,
                "headers": _HEADER,
                "result_sha256": _RESULT_SHA256,
                "secret": _SECRET_TOKEN,
                "path": _POSIX_PATH,
            },
        )

    combined = _operational_text(sink, stream, component="cleanup")
    _assert_no_markers(combined)
    assert "safe summary" in combined or "cleanup." in combined


def test_access_path_never_logs_raw_url_query_headers_cookie_body_or_text() -> None:
    sink, stream = _configure()
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    @app.post("/items/{item_id}")
    async def item(item_id: str) -> dict[str, str]:
        return {"item_id": item_id}

    headers = {
        "Authorization": "Bearer SYNTHETIC_HEADER_509",
        "Cookie": "session=SYNTHETIC_COOKIE_509",
        "X-Api-Key": _SECRET_TOKEN,
    }
    with TestClient(app) as client:
        response = client.post(
            f"/items/{_PATH_USER}?token=SYNTHETIC_QUERY_509",
            headers=headers,
            json={"prompt": _RAW_TEXT, "body": _RAW_TEXT_2},
        )
    assert response.status_code == 200
    events = sink.find(event="api.http.request")
    assert len(events) == 1
    combined = stream.getvalue() + events[0].to_json()
    _assert_no_markers(combined)
    assert events[0].fields["route"] == "/items/{item_id}"


def test_sanitize_traceback_text_masks_paths_messages_and_secrets() -> None:
    raw = (
        "Traceback (most recent call last):\n"
        f'  File "{_POSIX_PATH}", line 42, in run\n'
        f'    raise RuntimeError("{_RAW_TEXT} {_URL} {_SECRET_TOKEN}")\n'
        f'  File "{_WINDOWS_PATH}", line 7, in helper\n'
        f"    helper({_RAW_TEXT_2!r})\n"
        f"RuntimeError: {_EXC_MESSAGE} {_URL} {_HEADER} "
        f"result_sha256={_RESULT_SHA256}\n"
    )

    sanitized = sanitize_traceback_text(raw)

    assert "Traceback (most recent call last):" in sanitized
    assert "RuntimeError" in sanitized
    assert "secret.txt" in sanitized
    assert "<redacted-exception-message>" in sanitized
    assert "<redacted-traceback-line>" in sanitized
    _assert_no_markers(sanitized)
    assert _PATH_USER not in sanitized
    assert "/home/" not in sanitized
    assert "C:\\Users" not in sanitized


def test_sanitize_traceback_text_redacts_non_indented_continuation_lines() -> None:
    raw = (
        "Traceback (most recent call last):\n"
        f'  File "{_POSIX_PATH}", line 12, in run\n'
        "    raise RuntimeError('message')\n"
        f"RuntimeError: first line {_RAW_TEXT}\n"
        f"{_GHP_TOKEN}\n"
        f"{_JWT}\n"
        f"{_ARBITRARY_WORD}\n"
        f"{_ARBITRARY_CAMEL_WORD}\n"
    )

    sanitized = sanitize_traceback_text(raw)

    assert "Traceback (most recent call last):" in sanitized
    assert "RuntimeError" in sanitized
    assert "<redacted-exception-message>" in sanitized
    assert "<redacted-traceback-line>" in sanitized
    for secret in (
        _GHP_TOKEN,
        _JWT,
        _ARBITRARY_WORD,
        _ARBITRARY_CAMEL_WORD,
    ):
        assert secret not in sanitized
    _assert_no_markers(sanitized)


def test_sanitize_traceback_text_rejects_token_like_exception_names() -> None:
    raw = (
        "Traceback (most recent call last):\n"
        f"{_GHP_TOKEN}\n"
        f"{_JWT}\n"
        f"{_ARBITRARY_WORD}\n"
        f"{_ARBITRARY_CAMEL_WORD}\n"
        "ValueError: safe message\n"
    )

    sanitized = sanitize_traceback_text(raw)

    assert "ValueError" in sanitized
    assert "<redacted-exception-message>" in sanitized
    for secret in (
        _GHP_TOKEN,
        _JWT,
        _ARBITRARY_WORD,
        _ARBITRARY_CAMEL_WORD,
    ):
        assert secret not in sanitized


def test_mcp_widget_template_body_is_not_logged() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            widget_generator=lambda integration, tool: _RAW_TEMPLATE,
        )

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "Read status",
                    "inputSchema": _MCP_INPUT_SCHEMA,
                    "outputSchema": _MCP_OUTPUT_SCHEMA,
                }
            ]

        async def widgets(integration, config):
            del integration, config
            return []

        manager.discover = discover
        manager.discover_widgets = widgets
        owner = uuid4()
        await manager.register(
            owner,
            IntegrationCreate(
                label="monitoring",
                kind=IntegrationKind.MCP_HTTP,
                endpoint="https://mcp.example.test/mcp",
            ),
        )

    sink = MemoryCaptureSink()
    stream = io.StringIO()
    shutdown_logging(timeout=2.0)
    configure_logging(LoggingRuntimeConfig(stream=stream, extra_sinks=[sink]))
    try:
        asyncio.run(exercise())
    finally:
        shutdown_logging(timeout=2.0)
    received = sink.find(event="widget.template.received")
    assert len(received) == 1
    assert received[0].component == "widget"
    assert received[0].fields["template_len"] == len(_RAW_TEMPLATE)
    serialized = "\n".join(
        json.dumps(item, ensure_ascii=False) for item in sink.dicts
    )
    output = stream.getvalue()
    assert _RAW_TEMPLATE not in serialized
    assert "SYNTHETIC_TEMPLATE_509_EPSILON" not in serialized
    assert _RAW_TEMPLATE not in output
    assert "SYNTHETIC_TEMPLATE_509_EPSILON" not in output


class _RecordingContentSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        self.records.append(dict(record))


class _RejectingDeltaStore(_FakeStore):
    async def delta(self, claim: Any, text: str) -> bool:
        del claim
        self.deltas.append(text)
        return False


def _chat_worker(
    tmp_path: Path,
    store: _FakeStore,
    provider: MockLLMProvider,
    *,
    owner: UUID,
    content_sink: _RecordingContentSink,
) -> ChatWorker:
    gateway = LLMGateway(
        cast(LLMProvider, provider),
        slot_store=LLMSlotStore.initialize(
            tmp_path / f"cleanup-chat-slot-{uuid4()}",
            subscription_id=owner,
        ),
        timeout_seconds=2,
    )
    policy = ContentCapturePolicy(
        ContentCaptureConfig(chat_logging=True),
        content_sink,
    )
    return ChatWorker(
        cast(PostgresChat, store),
        MainAgent(gateway, "mock-text"),
        owner,
        content_policy=policy,
    )


def test_chat_logging_records_cancelled_once_when_finish_delta_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content_sink = _RecordingContentSink()
    claim = _running_claim()
    store = _RejectingDeltaStore(
        claim_result=claim,
        history=[("user", "Hello")],
    )
    provider = MockLLMProvider(model="mock-text", deltas=(_RAW_CHAT_REPLY,))
    owner = uuid4()
    worker = _chat_worker(
        tmp_path,
        store,
        provider,
        owner=owner,
        content_sink=content_sink,
    )

    raw_final_calls: list[str] = []

    def spy_raw_jsonc_dedup_key() -> str | None:
        raw_final_calls.append("on_raw_final")
        return None

    monkeypatch.setattr(
        "pda_worker.chat.raw_jsonc_dedup_key",
        spy_raw_jsonc_dedup_key,
    )

    assert asyncio.run(worker.tick()) is True
    assert raw_final_calls == ["on_raw_final"]
    assert store.finished == [("chat.cancelled", None, None)]
    records = [
        record
        for record in content_sink.records
        if record.get("category") == ContentCategory.CHAT_LOGGING.value
    ]
    assert len(records) == 1
    assert records[0]["status"] == "cancelled"
    assert records[0]["assistant_response"] == _RAW_CHAT_REPLY
    assert not any(record.get("status") == "completed" for record in records)


def test_chat_logging_records_completed_once_when_finish_delta_is_accepted(
    tmp_path: Path,
) -> None:
    content_sink = _RecordingContentSink()
    claim = _running_claim()
    store = _FakeStore(
        claim_result=claim,
        history=[("user", "Hello")],
    )
    provider = MockLLMProvider(model="mock-text", deltas=(_RAW_CHAT_REPLY,))
    owner = uuid4()
    worker = _chat_worker(
        tmp_path,
        store,
        provider,
        owner=owner,
        content_sink=content_sink,
    )

    assert asyncio.run(worker.tick()) is True
    assert store.finished[0][0] == "chat.completed"
    records = [
        record
        for record in content_sink.records
        if record.get("category") == ContentCategory.CHAT_LOGGING.value
    ]
    assert len(records) == 1
    assert records[0]["status"] == "completed"
    assert records[0]["assistant_response"] == _RAW_CHAT_REPLY
    assert not any(record.get("status") == "cancelled" for record in records)


def test_sanitize_traceback_text_masks_extra_qualifiers_and_prefixed_lines() -> None:
    raw = (
        f"{_RAW_TEXT} Traceback (most recent call last):\n"
        f"ValueError [{_EXC_MESSAGE}]: {_URL}\n"
        f"{_RAW_TEXT_2}\n"
    )

    sanitized = sanitize_traceback_text(raw)

    assert "Traceback (most recent call last):" not in sanitized
    assert "ValueError" in sanitized
    assert "<redacted-exception-extra>" in sanitized
    assert "<redacted-exception-message>" in sanitized
    _assert_no_markers(sanitized)
    assert "<redacted-traceback-line>" in sanitized


def test_top_level_boundary_emits_single_masked_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def authorize(_request):
        return uuid4()

    app = create_app(authorize=authorize, origin="https://localhost:9444")
    secret_message = (
        f"{_EXC_MESSAGE} {_POSIX_PATH} {_WINDOWS_PATH} {_URL} {_HEADER} "
        f"{_SECRET_TOKEN} result_sha256={_RESULT_SHA256}"
    )

    @app.get("/boom")
    async def boom() -> dict[str, str]:
        raise ChatUnavailable(secret_message)

    with (
        caplog.at_level(logging.ERROR, logger="pda_api.main"),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        response = client.get("/boom")
    assert response.status_code == 503
    assert response.json()["code"] == "storage_unavailable"

    log_text = caplog.text
    assert "chat_storage_unavailable" in log_text
    assert log_text.count("Traceback (most recent call last):") == 1
    assert "ChatUnavailable" in log_text
    assert "<redacted-exception-message>" in log_text
    _assert_no_markers(log_text)
    assert "/home/" not in log_text
    assert "C:\\Users" not in log_text


def test_lower_layer_exception_logs_class_and_reason_without_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_message = f"{_EXC_MESSAGE} {_POSIX_PATH} {_URL} {_SECRET_TOKEN}"

    def failing_source(_owner_id, _payload):
        raise RuntimeError(secret_message)

    collector = BriefingSourceCollector({"server": failing_source})
    payload = ProactiveJobPayload(
        rule_id="rule-509",
        trigger="morning_briefing",
        category=ProactiveCategory.BRIEFING,
        due_at=datetime(2026, 12, 31, 12, 0, tzinfo=UTC),
    )
    with caplog.at_level(logging.WARNING, logger="pda_worker.proactive"):
        result = asyncio.run(collector.collect_detailed(uuid4(), payload))

    assert result.failed_sources == ("server",)
    log_text = caplog.text
    assert "briefing_source_failed" in log_text
    assert "exception_class=RuntimeError" in log_text
    assert "reason=internal_error" in log_text
    assert "Traceback" not in log_text
    _assert_no_markers(log_text)
