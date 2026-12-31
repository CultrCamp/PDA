"""Full-path E2E trace and bidirectional audit integration tests (LOG-44).

This suite executes one synthetic request through every logging hop without
touching external networks, AI providers, real PostgreSQL/Redis, or a real
server socket:

* API HTTP request via ``RequestLoggingMiddleware`` (ASGI in-process transport,
  no network port).
* Queue propagation via ``RequestQueue`` (child span, no fabricated job ID).
* Worker turn binding via ``ChatWorker`` / ``ChatTurnLifecycle`` with the real
  turn/job IDs.
* Gateway + router via ``LLMSlotStore`` / ``LLMGateway`` / ``PolicyLLMRouter``
  emitting ``gateway.slot.*`` and ``llm.request.*``.
* Tool execution via ``ChatToolSession`` emitting ``tool.call.*`` and a single
  ``emit_once`` ``tool.call.summary``.
* Audit coordination via ``AuditCoordinator`` and ``LoggingAuditBridge``
  emitting ``audit.tool.invoke`` with ``bridge_depth=1`` and
  ``source="logging_audit_bridge"``.
* Notification pipeline via ``NotificationService`` /
  ``NotificationDeliveryOrchestrator`` / ``NotifyWorker`` using an in-memory
  store and ``MockNotificationProvider``.

Verification uses isolated ``tmp_path`` files — a JSONL operational log, a
content sink file, and a SQLite LLM slot store created with
``LLMSlotStore.initialize`` — alongside an in-memory capture sink, in-memory
audit/receipt/notification stores, and a fake monotonic provider script.
``LoggingAuditView`` joins the JSONL file with the audit rows by ``trace_id``,
``job_id``, ``request_id`` and ``tool_call_id`` and is checked for clean
degradation when the JSONL file is removed.

Unverified items (explicitly NOT claimed as passing here):

* Real external LLM/AI providers, real MCP servers, real mail/webhook/push
  delivery, and any paid or external service call.
* ARM64 images/devices and real SBC deployment.
* Real browsers/devices, real microphone capture, and real voice listening.
* PostgreSQL via PGlite or a real PostgreSQL server (Node is not required and
  no PGlite process is started); Redis via ``fakeredis`` or a real Redis server
  (this scenario uses in-memory stores plus the ``tmp_path`` SQLite slot store
  and the ASGI transport, so no network server or ephemeral TCP port is
  allocated).
"""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI, Request
from pydantic import JsonValue
from starlette.types import ASGIApp, Receive, Scope, Send

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_agent_runtime.provider_router import (
    LLM_REQUEST_FINISHED,
    LLM_REQUEST_STARTED,
    PolicyLLMRouter,
    ProviderRoute,
    UsagePolicy,
    compute_key_scope_hash,
)
from pda_agent_runtime.tool_outcomes import TOOL_CALL_SUMMARY_EVENT
from pda_api.logging_middleware import (
    RequestLoggingMiddleware,
    restore_uvicorn_loggers,
)
from pda_api.realtime import (
    STREAM_SESSION_FINISHED,
    STREAM_SESSION_STARTED,
    StreamSessionTracker,
)
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.audit_bridge import (
    AUDIT_BRIDGE_SOURCE,
    LoggingAuditBridge,
    current_bridge_depth,
    should_ignore_for_audit_write,
)
from pda_logging.audit_view import LoggingAuditView
from pda_logging.content_sink import open_content_file_sink
from pda_logging.context import clear_trace, get_trace, trace_scope
from pda_logging.logging_audit import AuditCoordinator, AuditRecord
from pda_logging.testing import MemoryCaptureSink
from pda_notifications.channels.config import (
    NotificationRouting,
    WebhookChannelConfig,
)
from pda_notifications.channels.testing import MockNotificationProvider
from pda_notifications.delivery import NotificationDeliveryOrchestrator
from pda_notifications.model import NotificationCreate
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_notifications.worker import NotifyWorker
from pda_persistence.chat import EventType, Turn
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMEvent,
    LLMRequest,
    LLMToolCall,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_request_queue import QueueConfig, RequestQueue
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Policy,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
    Trace,
    content_hash,
)
from pda_worker.chat import ChatWorker
from pda_worker.chat_tools import tool_alias

MODEL = "mock-text"
OWNER = UUID("00000000-0000-4000-8000-000000000536")
TURN_ID = UUID("11111111-1111-4111-8111-111111111111")
TOOL_CALL_ID = "call-e2e-536"
AUDIT_RECORD_ID = "audit-row-e2e-536"

USER_SECRET = "SYNTH_USER_TEXT_536_SHOULD_NOT_LEAK"
ASSISTANT_SECRET = "SYNTH_ASSISTANT_TEXT_536_SHOULD_NOT_LEAK"
TOOL_ARG_SECRET = "SYNTH_TOOL_ARGUMENT_536_SHOULD_NOT_LEAK"
TOOL_RESULT_SECRET = "SYNTH_TOOL_RESULT_536_SHOULD_NOT_LEAK"
STREAM_FRAME_SECRET = "SYNTH_STREAM_FRAME_536_SHOULD_NOT_LEAK"
SECRET_KEY = "sk-test-secret-536-abcdefghijklmnop"
PATH_SECRET = "/home/alice/private/secret-536.txt"
QUERY_SECRET = "SYNTH_QUERY_536"
URL_SECRET = f"https://example.invalid/private?token={QUERY_SECRET}"
HEADER_SECRET = "Bearer SYNTH_HEADER_536_TOKEN"
CLIENT_REQUEST_ID_SECRET = "SYNTH_CLIENT_REQUEST_ID_536"
COOKIE_SECRET = "SYNTH_COOKIE_536_VALUE"
BODY_SECRET = "SYNTH_BODY_536_VALUE"
NOTIFICATION_SUMMARY_SECRET = "SYNTH_NOTIFICATION_SUMMARY_536"
NOTIFICATION_ENDPOINT_SECRET = "https://hooks.example.invalid/SYNTH_ENDPOINT_536"
NOTIFICATION_SOURCE_SECRET = "SYNTH_SOURCE_REF_536"
NOTIFICATION_DEDUP_SECRET = "SYNTH_DEDUP_KEY_536"

TERMINAL_EVENTS = (
    "chat.turn.completed",
    TOOL_CALL_SUMMARY_EVENT,
    STREAM_SESSION_FINISHED,
)

_HOP_COMPONENTS = frozenset(
    {
        "api",
        "chat",
        "gateway",
        "provider",
        "tool",
        "audit",
        "notification",
        "stream",
    }
)


@pytest.fixture(autouse=True)
def _isolated_logging() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    restore_uvicorn_loggers()
    clear_trace()


class _ValueArguments(ToolArguments):
    value: str = ""


class _SeedRequestTraceMiddleware:
    """Seed ``scope["state"]["trace_id"]`` like the production request context.

    The real server's outer request-context middleware stores a ``UUID`` trace
    id on ``request.state.trace_id`` before ``RequestLoggingMiddleware`` runs
    (``apps/api/src/pda_api/main.py``). This tiny ASGI wrapper mirrors that
    contract so the middleware's trace id and the worker's
    ``str(claim.turn.trace_id)`` use the same canonical UUID string.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope.get("type") == "http":
            state = scope.get("state")
            if not isinstance(state, dict):
                state = {}
                scope["state"] = state
            state.setdefault("trace_id", uuid4())
        await self.app(scope, receive, send)


class _ScriptedProvider:
    """Synthetic provider with deterministic per-request scripts."""

    def __init__(self, scripts: list[dict[str, Any]]) -> None:
        self._scripts = scripts
        self.requests: list[LLMRequest] = []

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self._scripts) - 1)
        script = self._scripts[index]
        provider = MockLLMProvider(
            model=MODEL,
            deltas=script.get("deltas", ()),
            tool_calls=script.get("tool_calls", ()),
        )
        async for event in provider.stream(request):
            yield event

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


class _Store:
    """Minimal in-memory chat store for one synthetic turn."""

    def __init__(
        self,
        claim: Claim,
        history: list[tuple[str, str]],
    ) -> None:
        self._claim = claim
        self._history = history
        self.deltas: list[str] = []
        self.voices: list[str] = []
        self.finished: list[tuple[EventType, str | None, str | None]] = []

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        yield True

    async def record_worker_heartbeat(self, worker_id: UUID, status: str) -> None:
        del worker_id, status

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        del owner_id, worker_id
        return self._claim

    async def context(self, claim: Claim) -> list[tuple[str, str]]:
        del claim
        return list(self._history)

    async def delta(self, claim: Claim, text: str) -> bool:
        del claim
        self.deltas.append(text)
        return True

    async def voice(self, claim: Claim, text: str) -> bool:
        del claim, text
        return True

    async def renew_lease(self, claim: Claim) -> bool:
        del claim
        return False

    async def finish(
        self,
        claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
        parts: tuple[object, ...] = (),
    ) -> None:
        del claim, parts
        self.finished.append((event_type, reply, code))


class _AuditTransaction:
    def __init__(self, store: _AuditStore) -> None:
        self._store = store
        self.state: dict[str, Any] = {}
        self.rows: list[AuditRecord] = []
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        self.committed = True
        self._store.records.extend(self.rows)

    def rollback(self) -> None:
        self.rolled_back = True
        self.rows.clear()
        self.state.clear()


class _AuditStore:
    """In-memory audit table double implementing the read/write protocols."""

    def __init__(self) -> None:
        self.records: list[AuditRecord] = []
        self.write_count = 0

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        del dedup_key
        self.write_count += 1
        if tx is not None:
            tx.rows.append(record)
        else:
            self.records.append(record)
        return f"audit-row-{self.write_count}"

    def query_audits(
        self,
        *,
        trace_id: str | None = None,
        job_id: str | None = None,
        request_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> list[AuditRecord]:
        provided = {
            key: value
            for key, value in {
                "trace_id": trace_id,
                "job_id": job_id,
                "request_id": request_id,
                "tool_call_id": tool_call_id,
            }.items()
            if value is not None
        }
        return [
            record
            for record in self.records
            if any(
                getattr(record, key, None) == value
                for key, value in provided.items()
            )
        ]


def _tool_result() -> dict[str, JsonValue]:
    return {
        "state": "ok",
        "note": TOOL_RESULT_SECRET,
        "path": PATH_SECRET,
        "url": URL_SECRET,
    }


def _tool_service() -> ToolService:
    async def invoke(
        arguments: ToolArguments, trace: Trace
    ) -> dict[str, JsonValue]:
        del arguments, trace
        return _tool_result()

    tool = RegisteredTool(
        ToolDefinition(
            tool_id="e2e.fixture",
            effect=Effect.TASK_READ,
            argument_type=_ValueArguments,
            roles=frozenset({"owner"}),
            resources=frozenset({"tasks"}),
        ),
        invoke,
    )
    return ToolService(
        MemoryToolStore(),
        ToolRegistry([tool]),
        policy=Policy(version=7),
    )


async def _run_notification(
    owner: UUID,
) -> tuple[int, Any, MockNotificationProvider]:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)

    def clock() -> datetime:
        return now

    store = InMemoryNotificationStore()
    service = NotificationService(store, now=clock)
    provider = MockNotificationProvider("webhook")
    orchestrator = NotificationDeliveryOrchestrator(
        store,
        service=service,
        now=clock,
        providers={"webhook": provider},
    )
    worker = NotifyWorker(
        store,
        orchestrator=orchestrator,
        service=service,
        now=clock,
        worker_id="worker-e2e-536",
    )
    await store.save_channel(
        owner,
        "webhook",
        WebhookChannelConfig(
            enabled=True,
            url=NOTIFICATION_ENDPOINT_SECRET,
        ),
        now,
    )
    await store.set_routing(
        owner,
        NotificationRouting(
            direct={"LOW": ("webhook",)},
            fallback={},
        ),
        now,
    )
    notification = await orchestrator.create_and_schedule(
        owner,
        NotificationCreate(
            severity="LOW",
            type="incident.opened",
            source_ref=NOTIFICATION_SOURCE_SECRET,
            summary=f"{NOTIFICATION_SUMMARY_SECRET} {URL_SECRET}",
            dedup_key=NOTIFICATION_DEDUP_SECRET,
            deep_link="/app/inbox/e2e-536",
        ),
    )
    result = await worker.tick()
    return result.sent, notification, provider


def _parse_jsonl(path: Path) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _event_trace(event: dict[str, Any]) -> dict[str, Any]:
    trace = event.get("trace")
    return trace if isinstance(trace, dict) else {}


def _assert_sensitive_absent(text: str, digest: str) -> None:
    for sentinel in (
        USER_SECRET,
        ASSISTANT_SECRET,
        TOOL_ARG_SECRET,
        TOOL_RESULT_SECRET,
        STREAM_FRAME_SECRET,
        SECRET_KEY,
        PATH_SECRET,
        URL_SECRET,
        QUERY_SECRET,
        HEADER_SECRET,
        CLIENT_REQUEST_ID_SECRET,
        COOKIE_SECRET,
        BODY_SECRET,
        NOTIFICATION_SUMMARY_SECRET,
        NOTIFICATION_ENDPOINT_SECRET,
        NOTIFICATION_SOURCE_SECRET,
        NOTIFICATION_DEDUP_SECRET,
        digest,
    ):
        assert sentinel not in text


def test_single_request_reconstructs_full_trace_and_bidirectional_audit(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "operational.jsonl"
    content_path = tmp_path / "content.jsonl"
    content_sink = open_content_file_sink(content_path)
    assert content_sink.enabled is True
    capture = MemoryCaptureSink()
    runtime = configure_logging(
        LoggingRuntimeConfig(
            level="debug",
            format="json",
            file=log_path,
            stream=io.StringIO(),
            third_party_levels={"httpx2": "warning"},
            extra_sinks=(capture,),
        )
    )
    assert runtime.config.format == "json"

    state: dict[str, Any] = {}
    tool_digest = content_hash(_tool_result())

    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    @app.post("/e2e/{item_id}")
    async def e2e(item_id: str, request: Request) -> dict[str, bool]:
        del item_id
        current = get_trace()
        assert current is not None
        assert current.trace_id is not None
        assert current.request_id is not None
        assert current.span_id is not None
        trace_id = current.trace_id
        request_id = current.request_id
        root_span_id = current.span_id
        state["trace_id"] = trace_id
        state["request_id"] = request_id
        state["root_span_id"] = root_span_id
        state["body"] = await request.body()

        claim = Claim(
            Turn(
                id=TURN_ID,
                conversation_id=uuid4(),
                state="running",
                trace_id=UUID(trace_id),
                version=2,
            ),
            UUID(request_id),
            uuid4(),
            1,
            1,
            "concise",
            owner_id=OWNER,
        )
        state["turn_id"] = str(TURN_ID)

        store = _Store(claim, [("user", USER_SECRET)])
        audit_store = _AuditStore()
        state["audit_store"] = audit_store
        coordinator = AuditCoordinator(audit_store)
        bridge = LoggingAuditBridge()
        state["bridge"] = bridge
        service = _tool_service()

        provider = _ScriptedProvider(
            [
                {
                    "deltas": (),
                    "tool_calls": (
                        LLMToolCall(
                            id=TOOL_CALL_ID,
                            name=tool_alias("e2e.fixture"),
                            arguments=json.dumps(
                                {"value": TOOL_ARG_SECRET},
                                ensure_ascii=False,
                            ),
                        ),
                    ),
                },
                {
                    "deltas": (
                        json.dumps(
                            {
                                "version": 1,
                                "chat": ASSISTANT_SECRET,
                                "voice": ASSISTANT_SECRET,
                            },
                            ensure_ascii=False,
                        ),
                    )
                },
            ]
        )
        slot_store = LLMSlotStore.initialize(
            tmp_path / f"slot-{uuid4()}",
            subscription_id=OWNER,
        )
        state["slot_store"] = slot_store
        gateway = LLMGateway(
            provider,
            slot_store=slot_store,
            timeout_seconds=2,
        )
        router = PolicyLLMRouter(
            [
                ProviderRoute(
                    provider_id=OWNER,
                    provider_key="primary",
                    model=MODEL,
                    key_scope_hash=compute_key_scope_hash(
                        "https://llm.example.invalid/v1",
                        "synthetic-key-536",
                    ),
                    gateway=gateway,
                    policy=UsagePolicy(),
                )
            ],
            allow_fallback=False,
            rate_limit_retry_delays=(0.0,),
        )
        worker = ChatWorker(
            cast(PostgresChat, store),
            MainAgent(router, MODEL),
            OWNER,
            tool_service=service,
            content_sink=content_sink,
            result_allowlists={
                "e2e.fixture": {"state", "note", "path", "url"}
            },
        )
        queue = RequestQueue(QueueConfig(concurrency=1))
        stream_tracker = StreamSessionTracker(session_id="stream-e2e-536")
        assert stream_tracker.started() is True
        assert stream_tracker.record_frame(STREAM_FRAME_SECRET) is True

        async def job() -> None:
            queued = get_trace()
            assert queued is not None
            assert queued.trace_id == trace_id
            assert queued.parent_span_id == root_span_id
            assert queued.span_id is not None
            assert queued.span_id != root_span_id
            assert queued.job_id is None
            assert queued.turn_id is None
            state["queue_span_id"] = queued.span_id
            assert await worker.tick() is True
            assert store.finished == [
                ("chat.completed", ASSISTANT_SECRET, None)
            ]

            with trace_scope(
                job_id=str(TURN_ID),
                turn_id=str(TURN_ID),
                request_id=request_id,
            ):
                record = AuditRecord(
                    event_id="evt-e2e-536",
                    domain="tool",
                    action="invoke",
                    actor_scope="user",
                    object_ref="tool:e2e.fixture",
                    outcome="ok",
                    reason="succeeded",
                    trace_id=trace_id,
                    job_id=str(TURN_ID),
                    request_id=request_id,
                    tool_call_id=TOOL_CALL_ID,
                    policy_version="policy-v7",
                    metadata={
                        "safe_field": "value",
                        "password": SECRET_KEY,
                        "result_sha256": tool_digest,
                    },
                )
                state["audit_record"] = record
                transaction = _AuditTransaction(audit_store)
                committed = coordinator.execute_in_transaction(
                    lambda: transaction,
                    lambda tx: tx.state.__setitem__("tool_audit", True),
                    record,
                )
                assert committed is True
                assert transaction.committed is True
                assert transaction.rolled_back is False
                state["audit_committed"] = committed
                assert (
                    bridge.emit_committed_audit(
                        record,
                        audit_record_id=AUDIT_RECORD_ID,
                    )
                    is True
                )
                assert bridge.loop_blocked_count == 0
                assert current_bridge_depth() == 0
                # Layer 3 guard: a bridged event must never become an audit row.
                bridged = [
                    event
                    for event in capture.events
                    if event.event == "audit.tool.invoke"
                ]
                assert len(bridged) == 1
                assert should_ignore_for_audit_write(bridged[0]) is True
                assert audit_store.write_count == 1
                assert len(audit_store.records) == 1

                sent, notification, _provider = await _run_notification(OWNER)
                assert sent == 1
                state["notification_id"] = notification.id

        await queue.submit(job)
        assert stream_tracker.finish(outcome="ok") is True
        assert stream_tracker.finish(outcome="ok") is False
        return {"ok": True}

    async def exercise() -> httpx2.Response:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(
                app=_SeedRequestTraceMiddleware(app),
            ),
            base_url="https://localhost:9444",
        ) as client:
            return await client.post(
                f"/e2e/SYNTH_SEGMENT_536?token={QUERY_SECRET}",
                headers={
                    "Authorization": HEADER_SECRET,
                    "Cookie": f"session={COOKIE_SECRET}",
                    "X-Api-Key": SECRET_KEY,
                    "X-Request-Id": CLIENT_REQUEST_ID_SECRET,
                },
                json={"secret": BODY_SECRET},
            )

    try:
        response = asyncio.run(exercise())
    finally:
        created_slot_store = state.get("slot_store")
        if isinstance(created_slot_store, LLMSlotStore):
            created_slot_store.close()
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert state["body"] == json.dumps(
        {"secret": BODY_SECRET},
        separators=(",", ":"),
    ).encode("utf-8")

    trace_id = state["trace_id"]
    request_id = state["request_id"]
    root_span_id = state["root_span_id"]
    queue_span_id = state["queue_span_id"]
    turn_id = state["turn_id"]
    bridge = state["bridge"]
    audit_store = state["audit_store"]
    audit_record = state["audit_record"]

    # Explicitly exercise the audit bridge loop guard with a bridged record
    # while logging is still live: it must be refused and counted, with no
    # additional operational event captured.
    bridged_record = AuditRecord(
        event_id="evt-e2e-bridge-loop",
        domain="tool",
        action="invoke",
        actor_scope="user",
        object_ref="tool:e2e.fixture",
        outcome="ok",
        metadata={"bridge_depth": 1, "source": AUDIT_BRIDGE_SOURCE},
    )
    assert bridge.loop_blocked_count == 0
    before_count = len(capture.events)
    assert bridge.emit_committed_audit(bridged_record) is False
    assert bridge.loop_blocked_count == 1
    assert len(capture.events) == before_count
    assert current_bridge_depth() == 0

    assert shutdown_logging(timeout=5.0) is True
    assert content_sink.close(timeout=5.0) is True
    assert log_path.exists()
    assert content_path.exists()
    assert content_path.read_text(encoding="utf-8") == ""

    raw_file_events = _parse_jsonl(log_path)
    assert raw_file_events
    capture_events = capture.dicts
    assert capture_events
    # Ignore unrelated third-party startup diagnostics (for example the event
    # loop proactor or httpx client setup) that are emitted before the request
    # trace exists; they are not part of any hop in this request.
    for event in raw_file_events:
        trace = _event_trace(event)
        if trace.get("trace_id") is not None:
            assert trace["trace_id"] == trace_id, event.get("event")
    for event in capture_events:
        trace = _event_trace(event)
        if trace.get("trace_id") is not None:
            assert trace["trace_id"] == trace_id, event.get("event")
    file_events = [
        event
        for event in raw_file_events
        if event.get("component") in _HOP_COMPONENTS
    ]
    trace_capture_events = [
        event
        for event in capture_events
        if event.get("component") in _HOP_COMPONENTS
    ]
    trace_scoped_capture_events = [
        event
        for event in capture_events
        if _event_trace(event).get("trace_id") == trace_id
    ]
    assert file_events
    assert trace_capture_events
    assert trace_scoped_capture_events

    # Every hop event belongs to the single trace and no hop event is emitted
    # with a missing trace_id.
    for event in file_events:
        trace = _event_trace(event)
        assert trace.get("trace_id") == trace_id, event.get("event")
    for event in trace_capture_events:
        trace = _event_trace(event)
        assert trace.get("trace_id") == trace_id, event.get("event")

    event_names = [event["event"] for event in file_events]
    for required in (
        "api.http.request",
        "chat.turn.claimed",
        "chat.turn.started",
        "chat.attempt.started",
        "chat.turn.completed",
        "gateway.slot.acquire",
        "gateway.slot.release",
        LLM_REQUEST_STARTED,
        LLM_REQUEST_FINISHED,
        "tool.call.proposed",
        "tool.call.claimed",
        "tool.call.finished",
        TOOL_CALL_SUMMARY_EVENT,
        "audit.tool.invoke",
        "notification.dedup.evaluated",
        "notification.channel.selected",
        "notification.delivery.finished",
        STREAM_SESSION_STARTED,
        STREAM_SESSION_FINISHED,
    ):
        assert required in event_names, required

    # Worker binds the real turn/job IDs; gateway and tool events inherit them
    # while the tool call carries its own tool_call_id.
    chat_started = next(
        event
        for event in file_events
        if event["event"] == "chat.turn.started"
    )
    assert _event_trace(chat_started)["turn_id"] == turn_id
    assert _event_trace(chat_started)["job_id"] == turn_id
    assert _event_trace(chat_started)["request_id"] == str(UUID(request_id))
    slot_acquire = next(
        event
        for event in file_events
        if event["event"] == "gateway.slot.acquire"
    )
    assert _event_trace(slot_acquire)["job_id"] == turn_id
    tool_summary = next(
        event
        for event in file_events
        if event["event"] == TOOL_CALL_SUMMARY_EVENT
    )
    assert _event_trace(tool_summary)["job_id"] == turn_id
    assert _event_trace(tool_summary)["tool_call_id"] == TOOL_CALL_ID

    # Terminal events are emitted exactly once in both the capture sink and the
    # JSONL operational log file.
    for terminal_event in TERMINAL_EVENTS:
        assert event_names.count(terminal_event) == 1, terminal_event
        capture_names = [event["event"] for event in trace_capture_events]
        assert capture_names.count(terminal_event) == 1, terminal_event

    # Valid parent/child span linkage across all emitted spans. The API
    # middleware root has no parent; every other emitted span points to a
    # parent span that appears in the same trace (or to the known queue/root
    # spans) and never to itself.
    known_spans = {
        trace["span_id"]
        for event in file_events
        for trace in [_event_trace(event)]
        if isinstance(trace.get("span_id"), str)
    }
    known_spans.update({root_span_id, queue_span_id})
    api_events = [
        event for event in file_events if event["event"] == "api.http.request"
    ]
    assert len(api_events) == 1
    assert _event_trace(api_events[0])["span_id"] == root_span_id
    assert "parent_span_id" not in _event_trace(api_events[0])
    for event in file_events:
        trace = _event_trace(event)
        span_id = trace.get("span_id")
        parent_span_id = trace.get("parent_span_id")
        if not isinstance(span_id, str):
            continue
        assert span_id in known_spans
        if span_id == root_span_id:
            assert parent_span_id is None
            continue
        assert isinstance(parent_span_id, str) and parent_span_id
        assert parent_span_id in known_spans, (
            event["event"],
            span_id,
            parent_span_id,
        )
        assert parent_span_id != span_id

    # Audit bridge markers; the only loop-guard refusal is the explicit
    # bridged-record replay exercised above.
    bridge_events = [
        event for event in file_events if event["event"] == "audit.tool.invoke"
    ]
    assert len(bridge_events) == 1
    bridge_event = bridge_events[0]
    assert bridge_event["component"] == "audit"
    assert bridge_event["fields"]["bridge_depth"] == 1
    assert bridge_event["fields"]["source"] == AUDIT_BRIDGE_SOURCE
    assert bridge_event["fields"]["audit_bridge"] is True
    assert bridge_event["fields"]["audit_record_id"] == AUDIT_RECORD_ID
    assert bridge_event["trace"]["trace_id"] == trace_id
    assert bridge_event["trace"]["job_id"] == turn_id
    assert bridge_event["trace"]["request_id"] == request_id
    assert bridge_event["trace"]["tool_call_id"] == TOOL_CALL_ID
    assert bridge.loop_blocked_count == 1
    assert bridge.emitted_count == 1
    assert bridge.failure_count == 0
    assert current_bridge_depth() == 0
    # Replaying the same audit record ID must not duplicate the bridge event.
    assert (
        bridge.emit_committed_audit(
            audit_record,
            audit_record_id=AUDIT_RECORD_ID,
        )
        is False
    )
    assert bridge.emitted_count == 1
    assert bridge.loop_blocked_count == 1
    assert len(audit_store.records) == 1
    assert audit_store.write_count == 1
    assert should_ignore_for_audit_write(bridge_event) is True

    # Notification events are linked to the trace and real job ID.
    notification_events = [
        event
        for event in file_events
        if event["component"] == "notification"
    ]
    assert notification_events
    for event in notification_events:
        trace = _event_trace(event)
        assert trace.get("trace_id") == trace_id
        assert trace.get("job_id") == turn_id

    # LoggingAuditView joins the JSONL operational log with the audit row by
    # each supported correlation id.
    view = LoggingAuditView(audit_store, log_path)
    for query_kwargs in (
        {"trace_id": trace_id},
        {"job_id": turn_id},
        {"request_id": request_id},
        {"tool_call_id": TOOL_CALL_ID},
    ):
        result = view.query(**query_kwargs)
        assert result.operational_log_source == "jsonl_file"
        assert result.operational_log_unavailable is False
        assert result.audits == (audit_record,)
        assert result.operational_events
        assert any(
            event["event"] == "audit.tool.invoke"
            for event in result.operational_events
        )

    trace_result = view.query(trace_id=trace_id)
    view_event_names = [
        event["event"] for event in trace_result.operational_events
    ]
    assert "api.http.request" in view_event_names
    assert "chat.turn.completed" in view_event_names
    assert "gateway.slot.acquire" in view_event_names
    assert LLM_REQUEST_FINISHED in view_event_names
    assert TOOL_CALL_SUMMARY_EVENT in view_event_names
    assert "audit.tool.invoke" in view_event_names
    assert "notification.delivery.finished" in view_event_names
    assert STREAM_SESSION_FINISHED in view_event_names

    # Audit record metadata was sanitized and never contains the raw result
    # hash or secret values.
    assert audit_record.metadata["safe_field"] == "value"
    assert "password" not in audit_record.metadata
    assert "result_sha256" not in audit_record.metadata
    audit_repr = json.dumps(asdict(audit_record), ensure_ascii=False, default=str)
    _assert_sensitive_absent(audit_repr, tool_digest)
    assert "result_sha256" not in audit_repr

    # Sensitive raw text, secrets, paths, URLs, headers and tool hashes never
    # reach the operational JSONL log, the request-trace capture events, or the
    # view results. Trace-less third-party diagnostics (for example the test
    # HTTP client's own request log) are not application operational events;
    # the full JSONL log check still verifies they are redacted at the
    # formatter boundary.
    jsonl_text = log_path.read_text(encoding="utf-8")
    capture_text = json.dumps(trace_scoped_capture_events, ensure_ascii=False)
    view_text = json.dumps(
        [event for event in trace_result.operational_events],
        ensure_ascii=False,
    )
    _assert_sensitive_absent(jsonl_text, tool_digest)
    _assert_sensitive_absent(capture_text, tool_digest)
    _assert_sensitive_absent(view_text, tool_digest)
    assert "result_sha256" not in audit_repr
    # No structured result_sha256 field is present in operational logs or the
    # audit view. The existing legacy chat_tools INFO line keeps only its
    # redacted placeholder (never the raw hash) per its preserved contract.
    assert '"result_sha256":' not in jsonl_text
    assert '"result_sha256":' not in view_text
    for line in jsonl_text.splitlines():
        if "result_sha256" in line:
            assert "result_sha256=<redacted-hash>" in line
            assert tool_digest not in line

    # Structured tool events and the audit view must not carry a
    # result_sha256 field or hash.
    structured_tool_events = [
        event
        for event in file_events
        if event.get("component") == "tool"
    ]
    assert structured_tool_events
    for event in structured_tool_events:
        assert "result_sha256" not in event.get("fields", {})
        assert tool_digest not in json.dumps(event, ensure_ascii=False)
    assert tool_digest not in view_text

    # Removing the JSONL operational log degrades cleanly: audit records remain
    # visible and the view explicitly reports the unavailable operational log.
    log_path.unlink()
    degraded = LoggingAuditView(audit_store, log_path).query(trace_id=trace_id)
    assert degraded.operational_log_unavailable is True
    assert degraded.operational_log_source == "unavailable"
    assert degraded.operational_events == ()
    assert degraded.audits == (audit_record,)
