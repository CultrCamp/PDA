"""PostgreSQL storage and HTTP API seam for context capture (issue #195)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from secrets import token_bytes
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import Request
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_memory import MemoryEngine, MemoryProposal, MemorySource
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.capture_limits import prepare_capture_payload
from pda_persistence.context_capture import (
    CaptureConfigView,
    CaptureRetentionConfig,
    ContextCaptureConflict,
    ContextCaptureInvalid,
    ContextCaptureMissing,
    ContextCaptureUnavailable,
    PostgresContextCapture,
    _export_target_id,
    soft_delete_captures_for_conversation,
    soft_delete_captures_for_memory,
    soft_delete_captures_for_turns,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.memory import PostgresMemoryStore
from pda_persistence.postgres import PostgresChat
from pda_persistence.schema import (
    auth_audit,
    character_bundle,
    context_capture,
    deletion_tombstone,
    message,
    owner,
    persona,
    persona_traits,
    settings,
)
from pda_persistence.schema import conversation as conversation_table
from pda_persistence.settings import ChatCipher
from pda_providers.capture import (
    CaptureComponent,
    CaptureKind,
    CaptureLocation,
    CaptureOutcome,
    CaptureStepRecord,
    CaptureStreamKind,
    CaptureUsage,
)
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCaptureContext,
    LLMEvent,
    LLMRequest,
    LLMStreamRef,
    LLMToolCall,
    LLMToolDefinition,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_worker.chat import ChatWorker

ORIGIN = "http://testserver"
MODEL = "mock-text"


def _components(
    turn_id: UUID,
    entries: list[tuple[CaptureLocation, CaptureKind, object, dict[str, object]]],
) -> tuple[CaptureComponent, ...]:
    del turn_id
    components: list[CaptureComponent] = []
    offset = 0
    for location, kind, body, ref in entries:
        text = (
            body
            if isinstance(body, str)
            else json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        )
        tokens = max(1, (len(text.strip()) + 3) // 4)
        components.append(
            CaptureComponent(
                location=location,
                kind=kind,
                chars=len(text),
                tokens=tokens,
                token_offset=offset,
                body=body,
                ref=ref,
            )
        )
        offset += tokens
    return tuple(components)


def _step(
    owner_id: UUID,
    *,
    stream_kind: CaptureStreamKind = "conversation",
    stream_id: UUID | None = None,
    turn_id: UUID | None = None,
    request_id: UUID | None = None,
    started_at: datetime,
    outcome: CaptureOutcome = "succeeded",
    error_code: str | None = None,
    character_id: UUID | None = None,
    character_name: str | None = "Aria",
    bundle_version: int | None = 3,
    memory_ids: tuple[UUID, ...] = (),
    components: tuple[CaptureComponent, ...] | None = None,
) -> CaptureStepRecord:
    stream_id = stream_id or uuid4()
    turn_id = turn_id or uuid4()
    turn_text = str(turn_id)
    if components is None:
        components = _components(
            turn_id,
            [
                (
                    "system",
                    "core_prompt",
                    "SYNTHETIC-CORE-PROMPT",
                    {"turn_id": turn_text, "message_index": 0},
                ),
                (
                    "messages",
                    "conversation_history",
                    "SYNTHETIC-USER-TEXT",
                    {"turn_id": turn_text, "message_index": 1},
                ),
                (
                    "tools",
                    "tool_definition",
                    {
                        "type": "function",
                        "function": {
                            "name": "lookup",
                            "parameters": {"type": "object"},
                        },
                    },
                    {"turn_id": turn_text, "tool_index": 0},
                ),
            ],
        )
    return CaptureStepRecord(
        id=uuid4(),
        owner_id=owner_id,
        stream_kind=stream_kind,
        stream_id=stream_id,
        turn_id=turn_id,
        trace_id=uuid4(),
        request_id=request_id or uuid4(),
        model="synthetic-model",
        provider_id=uuid4(),
        provider_key="synthetic-provider",
        core_prompt_version=1,
        prompt_hash="b" * 64,
        character_id=(
            character_id
            if character_id is not None
            else (uuid4() if character_name else None)
        ),
        character_name=character_name,
        bundle_version=bundle_version,
        outcome=outcome,
        error_code=error_code,
        started_at=started_at,
        ended_at=started_at + timedelta(seconds=1),
        usage=CaptureUsage(
            input_tokens=10, output_tokens=5, total_tokens=15, measured=True
        ),
        components=components,
        recalled_memory_ids=memory_ids,
    )


REDACTION_MARKERS = (
    "SYNTHETIC-CORE-196",
    "SYNTHETIC-TONE-196",
    "SYNTHETIC-CHARACTER-CARD-196",
    "SYNTHETIC-PERSONALITY-196",
    "SYNTHETIC-MEMORY-196",
    "SYNTHETIC-CHAT-196",
    "SYNTHETIC-TOOL-DEF-196",
    "SYNTHETIC-MAIL-QUERY-196",
    "SYNTHETIC-MAIL-BODY-196",
    "SYNTHETIC-CHARACTER-NAME-196",
)


def _redaction_components(
    turn_id: UUID,
) -> tuple[tuple[CaptureComponent, ...], tuple[CaptureComponent, ...]]:
    turn_text = str(turn_id)
    first = _components(
        turn_id,
        [
            (
                "system",
                "core_prompt",
                "SYNTHETIC-CORE-196",
                {"turn_id": turn_text, "message_index": 0},
            ),
            (
                "system",
                "tone",
                "SYNTHETIC-TONE-196",
                {"turn_id": turn_text, "message_index": 1},
            ),
            (
                "system",
                "character_card",
                "SYNTHETIC-CHARACTER-CARD-196",
                {"turn_id": turn_text, "message_index": 2},
            ),
            (
                "system",
                "personality_expression",
                "SYNTHETIC-PERSONALITY-196",
                {"turn_id": turn_text, "message_index": 3},
            ),
            (
                "system",
                "memory_recall",
                "SYNTHETIC-MEMORY-196",
                {"turn_id": turn_text, "message_index": 4},
            ),
            (
                "messages",
                "conversation_history",
                "SYNTHETIC-CHAT-196",
                {"turn_id": turn_text, "message_index": 5},
            ),
        ],
    )
    second = _components(
        turn_id,
        [
            (
                "tools",
                "tool_definition",
                {
                    "type": "function",
                    "function": {
                        "name": "SYNTHETIC-TOOL-DEF-196",
                        "parameters": {"type": "object"},
                    },
                },
                {"turn_id": turn_text, "tool_index": 0},
            ),
            (
                "messages",
                "tool_call",
                {
                    "id": "call-196",
                    "type": "function",
                    "function": {
                        "name": "mail_search",
                        "arguments": '{"query":"SYNTHETIC-MAIL-QUERY-196"}',
                    },
                },
                {
                    "turn_id": turn_text,
                    "message_index": 0,
                    "tool_call_id": "call-196",
                },
            ),
            (
                "messages",
                "tool_result",
                "SYNTHETIC-MAIL-BODY-196",
                {
                    "turn_id": turn_text,
                    "message_index": 1,
                    "tool_call_id": "call-196",
                },
            ),
        ],
    )
    return first, second


def _canonical_text(body: object) -> str:
    if isinstance(body, str):
        return body
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def _projection(document: dict[str, Any]) -> dict[str, Any]:
    projected: dict[str, Any] = json.loads(json.dumps(document))
    projected.pop("exported_at")
    projected.pop("redacted")
    character = projected["stream"].get("character")
    if isinstance(character, dict):
        character.pop("name", None)
    for step in projected["steps"]:
        step["settings"].pop("character_name", None)
        for component in step["components"]:
            component.pop("body", None)
    return projected


async def _insert_owner(sessions, owner_id: UUID) -> None:
    async with sessions() as session, session.begin():
        await session.execute(insert(owner).values(id=owner_id))


async def _capture_state(
    sessions, owner_id: UUID
) -> dict[UUID, tuple[datetime | None, bytes]]:
    async with sessions() as session:
        rows = (
            (
                await session.execute(
                    select(
                        context_capture.c.id,
                        context_capture.c.deleted_at,
                        context_capture.c.components_cipher,
                    ).where(context_capture.c.owner_id == owner_id)
                )
            )
            .mappings()
            .all()
        )
    return {row["id"]: (row["deleted_at"], row["components_cipher"]) for row in rows}


async def _capture_tombstones(
    sessions, entity_ids: list[UUID]
) -> dict[UUID, dict[str, Any]]:
    async with sessions() as session:
        rows = (
            (
                await session.execute(
                    select(
                        deletion_tombstone.c.entity_id,
                        deletion_tombstone.c.scope_kind,
                        deletion_tombstone.c.propagation_state,
                        deletion_tombstone.c.deleted_at,
                        deletion_tombstone.c.version,
                    ).where(
                        deletion_tombstone.c.entity_type == "context_capture",
                        deletion_tombstone.c.entity_id.in_(entity_ids),
                    )
                )
            )
            .mappings()
            .all()
        )
    return {row["entity_id"]: dict(row) for row in rows}


def _assert_soft_deleted(
    state: dict[UUID, tuple[datetime | None, bytes]],
    step_id: UUID,
    now: datetime,
) -> None:
    deleted_at, components_cipher = state[step_id]
    assert deleted_at == now
    assert components_cipher == b""


def _assert_intact(
    state: dict[UUID, tuple[datetime | None, bytes]],
    step_id: UUID,
) -> None:
    deleted_at, components_cipher = state[step_id]
    assert deleted_at is None
    assert components_cipher != b""


def _capture_app(store: PostgresContextCapture, owner_id: UUID):
    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.context_capture = store
    return app


async def _audit_rows(sessions, trace_id: UUID) -> list[dict[str, Any]]:
    async with sessions() as session:
        rows = (
            (
                await session.execute(
                    select(auth_audit).where(auth_audit.c.trace_id == trace_id)
                )
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _serialized_audit(rows: list[dict[str, Any]]) -> str:
    return json.dumps(rows, default=str)


def test_capture_store_encrypts_components_and_requires_data_key(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            memory_id = uuid4()
            step = _step(
                owner_id,
                started_at=datetime(2026, 12, 26, 1, 0, tzinfo=UTC),
                memory_ids=(memory_id,),
                components=_components(
                    uuid4(),
                    [
                        (
                            "messages",
                            "conversation_history",
                            "SYNTHETIC-CAPTURE-SECRET",
                            {"turn_id": str(uuid4()), "message_index": 0},
                        )
                    ],
                ),
            )
            await store.record(step)

            async with sessions() as session:
                row = (
                    (
                        await session.execute(
                            select(
                                context_capture.c.components_cipher,
                                context_capture.c.key_version,
                                context_capture.c.recalled_memory_ids,
                            ).where(context_capture.c.id == step.id)
                        )
                    )
                    .mappings()
                    .one()
                )
            assert b"SYNTHETIC-CAPTURE-SECRET" not in row["components_cipher"]
            assert row["key_version"] == 1
            assert row["recalled_memory_ids"] == [memory_id]

            view = await store.steps(
                owner_id, "conversation", step.stream_id, include_bodies=True
            )
            assert len(view.steps) == 1
            assert view.steps[0].components[0].body == "SYNTHETIC-CAPTURE-SECRET"

            wrong_store = PostgresContextCapture(
                sessions, ChatCipher({1: token_bytes(32)}, active_version=1)
            )
            with pytest.raises(ContextCaptureUnavailable):
                await wrong_store.steps(
                    owner_id, "conversation", step.stream_id, include_bodies=True
                )

            assert await store.enabled(owner_id) is True
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(settings).values(
                        scope="diagnostics",
                        key="context_capture",
                        value={"enabled": False},
                        schema_version=1,
                        version=1,
                    )
                )
            assert await store.enabled(owner_id) is False
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_api_lists_streams_steps_and_exports_raw_json(
    postgres_dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            other_owner = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            base = datetime(2026, 12, 26, 1, 0, tzinfo=UTC)
            stream_a = uuid4()
            stream_b = uuid4()
            turn_id = uuid4()
            memory_id = uuid4()
            first = _step(
                owner_id,
                stream_id=stream_a,
                turn_id=turn_id,
                started_at=base,
                memory_ids=(memory_id,),
            )
            second = _step(
                owner_id,
                stream_id=stream_a,
                turn_id=turn_id,
                started_at=base + timedelta(seconds=1),
                outcome="failed",
                error_code="rate_limited",
                components=_components(
                    turn_id,
                    [
                        (
                            "messages",
                            "tool_result",
                            "SYNTHETIC-TOOL-RESULT",
                            {
                                "turn_id": str(turn_id),
                                "message_index": 0,
                                "tool_call_id": "call-1",
                            },
                        )
                    ],
                ),
            )
            other_stream = _step(
                owner_id,
                stream_id=stream_b,
                started_at=base + timedelta(seconds=2),
                character_name=None,
                bundle_version=None,
            )
            for item in (first, second, other_stream):
                await store.record(item)

            async def authorize(_request: Request) -> UUID:
                return owner_id

            async def authorize_other(_request: Request) -> UUID:
                return other_owner

            app = create_app(authorize=authorize, origin=ORIGIN)
            app.state.context_capture = store
            other_app = create_app(authorize=authorize_other, origin=ORIGIN)
            other_app.state.context_capture = store
            unauthenticated = create_app()
            unavailable_app = create_app(authorize=authorize, origin=ORIGIN)

            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN
            ) as client:
                listed = await client.get(
                    "/api/v1/diagnostics/context/streams?kind=conversation"
                )
                assert listed.status_code == 200, listed.text
                assert listed.headers["cache-control"] == "no-store"
                items = listed.json()["items"]
                assert [item["stream_id"] for item in items] == [
                    str(stream_b),
                    str(stream_a),
                ]
                summary = items[1]
                assert summary["kind"] == "conversation"
                assert summary["step_count"] == 2
                assert summary["character"]["name"] == "Aria"
                assert summary["character"]["bundle_version"] == 3
                assert summary["first_captured_at"].startswith("2026-12-26T01:00:00")
                assert summary["last_captured_at"].startswith("2026-12-26T01:00:02")
                assert items[0]["character"] is None
                assert "SYNTHETIC-" not in listed.text

                page_one = await client.get(
                    "/api/v1/diagnostics/context/streams?kind=conversation&limit=1"
                )
                assert page_one.json()["next_cursor"] == 1
                assert [item["stream_id"] for item in page_one.json()["items"]] == [
                    str(stream_b)
                ]
                page_two = await client.get(
                    "/api/v1/diagnostics/context/streams?kind=conversation&after=1&limit=1"
                )
                assert page_two.json()["next_cursor"] is None
                assert [item["stream_id"] for item in page_two.json()["items"]] == [
                    str(stream_a)
                ]
                empty_kind = await client.get(
                    "/api/v1/diagnostics/context/streams?kind=agentic_task_run"
                )
                assert empty_kind.json()["items"] == []

                steps = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/steps"
                )
                assert steps.status_code == 200, steps.text
                assert steps.headers["cache-control"] == "no-store"
                body = steps.json()
                assert body["stream"]["stream_id"] == str(stream_a)
                assert [item["id"] for item in body["steps"]] == [
                    str(first.id),
                    str(second.id),
                ]
                assert body["steps"][0]["turn_id"] == str(turn_id)
                assert body["steps"][1]["outcome"] == "failed"
                assert body["steps"][1]["error_code"] == "rate_limited"
                component = body["steps"][0]["components"][0]
                assert component["location"] == "system"
                assert component["kind"] == "core_prompt"
                assert component["body"] is None
                assert component["tokens"] > 0
                assert component["token_offset"] == 0
                assert component["chars"] > 0
                assert "SYNTHETIC-" not in steps.text

                with_bodies = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/steps?include_bodies=true"
                )
                assert with_bodies.status_code == 200
                assert with_bodies.headers["cache-control"] == "no-store"
                assert (
                    with_bodies.json()["steps"][0]["components"][0]["body"]
                    == "SYNTHETIC-CORE-PROMPT"
                )
                assert (
                    with_bodies.json()["steps"][0]["components"][1]["body"]
                    == "SYNTHETIC-USER-TEXT"
                )

                detail = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/steps/{second.id}"
                )
                assert detail.status_code == 200, detail.text
                assert detail.headers["cache-control"] == "no-store"
                assert detail.json()["components"][0]["body"] == "SYNTHETIC-TOOL-RESULT"

                exported = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/export"
                )
                assert exported.status_code == 200, exported.text
                assert exported.headers["cache-control"] == "no-store"
                assert exported.headers["content-type"].startswith("application/json")
                disposition = exported.headers["content-disposition"]
                assert re.fullmatch(
                    rf'attachment; filename="context-conversation-{stream_a}-\d{{8}}-raw\.json"',
                    disposition,
                )
                document = exported.json()
                assert document["format_version"] == 1
                assert document["redacted"] is False
                assert document["exported_at"].endswith("Z")
                assert document["stream"]["stream_id"] == str(stream_a)
                assert document["stream"]["step_count"] == 2
                assert document["stream"]["character"]["name"] == "Aria"
                assert len(document["steps"]) == 2
                exported_step = document["steps"][0]
                assert exported_step["request_id"] == str(first.request_id)
                assert exported_step["trace_id"] == str(first.trace_id)
                assert exported_step["turn_id"] == str(turn_id)
                assert exported_step["settings"] == {
                    "core_prompt_version": 1,
                    "prompt_hash": "b" * 64,
                    "character_id": str(first.character_id),
                    "character_name": "Aria",
                    "bundle_version": 3,
                    "model": "synthetic-model",
                    "provider_id": str(first.provider_id),
                    "provider_key": "synthetic-provider",
                }
                assert exported_step["usage"] == {
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "total_tokens": 15,
                    "measured": True,
                    "pricing_version": None,
                }
                assert exported_step["components"][0]["body"] == "SYNTHETIC-CORE-PROMPT"
                assert (
                    exported_step["components"][2]["body"]["function"]["name"]
                    == "lookup"
                )

                missing = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{uuid4()}/export"
                )
                assert missing.status_code == 404
                assert missing.json()["code"] == "not_found"
                assert missing.headers["cache-control"] == "no-store"

            exported_trace = UUID(exported.headers["x-trace-id"])
            audit_rows = await _audit_rows(sessions, exported_trace)
            assert len(audit_rows) == 1
            audit = audit_rows[0]
            assert audit["event"] == "diagnostics.context_exported"
            assert audit["outcome"] == "ok"
            assert audit["actor_id"] == owner_id
            assert audit["target_id"] == f"context_capture:conversation:{stream_a}:raw"
            assert audit["status_code"] == 200
            assert audit["error_code"] is None
            assert audit["occurred_at"].utcoffset() is not None
            assert "SYNTHETIC-" not in _serialized_audit(audit_rows)

            missing_trace = UUID(missing.headers["x-trace-id"])
            assert await _audit_rows(sessions, missing_trace) == []

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=other_app), base_url=ORIGIN
            ) as other_client:
                other_list = await other_client.get(
                    "/api/v1/diagnostics/context/streams"
                )
                assert other_list.status_code == 200
                assert other_list.json()["items"] == []
                other_steps = await other_client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/steps"
                )
                assert other_steps.status_code == 404
                assert other_steps.headers["cache-control"] == "no-store"
                other_export = await other_client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/export"
                )
                assert other_export.status_code == 404
                assert other_export.json()["code"] == "not_found"
                assert other_export.headers["cache-control"] == "no-store"

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=unauthenticated),
                base_url=ORIGIN,
            ) as anonymous:
                anonymous_streams = await anonymous.get(
                    "/api/v1/diagnostics/context/streams"
                )
                assert anonymous_streams.status_code == 401
                assert anonymous_streams.headers["cache-control"] == "no-store"
                anonymous_export = await anonymous.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/export"
                )
                assert anonymous_export.status_code == 401
                assert anonymous_export.headers["cache-control"] == "no-store"

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=unavailable_app),
                base_url=ORIGIN,
            ) as unavailable:
                response = await unavailable.get("/api/v1/diagnostics/context/streams")
                assert response.status_code == 503
                assert response.json()["code"] == "storage_unavailable"
                assert response.json()["reason"] == "store_not_configured"
                assert "reason" not in listed.json()
                assert response.headers["cache-control"] == "no-store"
            assert "SYNTHETIC-" not in caplog.text
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_gateway_tool_loop_steps_persist_and_read_back(
    postgres_dsn: str, tmp_path
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=3, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            call = LLMToolCall(id="call-1", name="lookup", arguments='{"q":"status"}')

            class _Provider:
                def __init__(self) -> None:
                    self.requests: list[LLMRequest] = []

                async def capabilities(self) -> LLMCapabilities:
                    return LLMCapabilities(frozenset({MODEL}))

                async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                    self.requests.append(request)
                    if len(self.requests) == 1:
                        provider = MockLLMProvider(
                            model=MODEL,
                            deltas=("확인해볼게요. ",),
                            tool_calls=(call,),
                        )
                    else:
                        provider = MockLLMProvider(
                            model=MODEL, deltas=("상태는 정상입니다.",)
                        )
                    async for event in provider.stream(request):
                        yield event

                async def cancel(self, request_id: UUID) -> CancelResult:
                    del request_id
                    return CancelResult.UNCONFIRMED

            class _Tools:
                definitions = (
                    LLMToolDefinition(
                        name="lookup",
                        description="Look up status",
                        parameters={
                            "type": "object",
                            "properties": {"q": {"type": "string"}},
                        },
                    ),
                )

                async def execute(self, call: LLMToolCall, *, request_id: UUID) -> str:
                    del call, request_id
                    return '{"state":"ok","note":"synthetic-tool-result"}'

            provider = _Provider()
            gateway = LLMGateway(
                provider,
                slot_store=LLMSlotStore.initialize(
                    tmp_path / "slot", subscription_id=owner_id
                ),
                timeout_seconds=2,
                capture=store,
                provider_id=uuid4(),
                provider_key="synthetic-provider",
            )
            agent = MainAgent(gateway, MODEL)
            stream_id = uuid4()
            turn_id = uuid4()
            trace_id = uuid4()
            capture = LLMCaptureContext(
                stream=LLMStreamRef("conversation", stream_id, owner_id),
                trace_id=trace_id,
                turn_id=turn_id,
                core_prompt_version=1,
                prompt_hash=agent.prompt_hash,
                character_name="Aria",
                bundle_version=3,
            )

            async def publish(_delta: object) -> bool:
                return True

            result = await agent.run_turn(
                uuid4(),
                1,
                "concise",
                [("user", "SYNTHETIC-TOOL-USER")],
                publish,
                tools=_Tools(),
                capture=capture,
            )
            assert result is not None
            assert len(provider.requests) == 2

            view = await store.steps(
                owner_id, "conversation", stream_id, include_bodies=True
            )
            assert len(view.steps) == 2
            assert [item.request_id for item in view.steps] == [
                request.request_id for request in provider.requests
            ]
            assert all(item.turn_id == turn_id for item in view.steps)
            assert all(item.trace_id == trace_id for item in view.steps)
            second = view.steps[1]
            kinds = [component.kind for component in second.components]
            assert "tool_definition" in kinds
            assert "tool_call" in kinds
            assert "tool_result" in kinds
            tool_call = next(
                component
                for component in second.components
                if component.kind == "tool_call"
            )
            assert tool_call.body == {
                "id": "call-1",
                "type": "function",
                "function": {"name": "lookup", "arguments": '{"q":"status"}'},
            }
            tool_result = next(
                component
                for component in second.components
                if component.kind == "tool_result"
            )
            assert tool_result.body == ('{"state":"ok","note":"synthetic-tool-result"}')
            definition = next(
                component
                for component in second.components
                if component.kind == "tool_definition"
            )
            assert isinstance(definition.body, dict)
            function = definition.body.get("function")
            assert isinstance(function, dict)
            assert function["name"] == "lookup"
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_chat_worker_captures_conversation_turn_into_postgres(
    postgres_dsn: str, tmp_path
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=3, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            chat = PostgresChat(sessions, cipher)
            conversation = await chat.ensure_owner_conversation(owner_id)
            character_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(character_bundle).values(
                        id=character_id,
                        owner_id=owner_id,
                        persona_id=conversation.persona_id,
                        name="Aria",
                        version=3,
                        model_id="hiyori",
                        rig_path="/models/hiyori/hiyori.json",
                    )
                )
                await session.execute(
                    update(conversation_table)
                    .where(conversation_table.c.id == conversation.id)
                    .values(character_id=character_id)
                )
            store = PostgresContextCapture(sessions, cipher)
            provider_id = uuid4()
            gateway = LLMGateway(
                MockLLMProvider(model=MODEL, deltas=("확인 응답입니다.",)),
                slot_store=LLMSlotStore.initialize(
                    tmp_path / "slot", subscription_id=owner_id
                ),
                timeout_seconds=2,
                capture=store,
                provider_id=provider_id,
                provider_key="synthetic-provider",
            )
            worker = ChatWorker(chat, MainAgent(gateway, MODEL), owner_id)
            turn = await chat.submit(
                owner_id,
                uuid4(),
                "SYNTHETIC-USER-MESSAGE",
                uuid4(),
            )
            assert await worker.tick() is True

            steps = await store.steps(
                owner_id,
                "conversation",
                conversation.id,
                include_bodies=True,
            )
            assert len(steps.steps) == 1
            step = steps.steps[0]
            assert step.stream_id == conversation.id
            assert step.turn_id == turn.id
            assert step.trace_id == turn.trace_id
            assert step.outcome == "succeeded"
            assert step.provider_id == provider_id
            assert step.settings.core_prompt_version == 1
            assert len(step.settings.prompt_hash) == 64
            assert step.settings.character_id == character_id
            assert step.settings.character_name == "Aria"
            assert step.settings.bundle_version == 3
            assert steps.stream.character is not None
            assert steps.stream.character.id == character_id
            assert steps.stream.character.name == "Aria"
            assert steps.stream.character.bundle_version == 3
            bodies = [
                component.body
                for component in step.components
                if component.kind == "conversation_history"
            ]
            assert "SYNTHETIC-USER-MESSAGE" in bodies
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_export_redacts_bodies_and_metadata(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            stream_id = uuid4()
            turn_id = uuid4()
            base = datetime(2026, 12, 26, 2, 0, tzinfo=UTC)
            first_components, second_components = _redaction_components(turn_id)
            first = _step(
                owner_id,
                stream_id=stream_id,
                turn_id=turn_id,
                started_at=base,
                character_name="SYNTHETIC-CHARACTER-NAME-196",
                bundle_version=4,
                components=first_components,
            )
            second = _step(
                owner_id,
                stream_id=stream_id,
                turn_id=turn_id,
                started_at=base + timedelta(seconds=1),
                character_name="SYNTHETIC-CHARACTER-NAME-196",
                bundle_version=4,
                outcome="failed",
                error_code="rate_limited",
                components=second_components,
            )
            await store.record(first)
            await store.record(second)

            raw = await store.export(
                owner_id, "conversation", stream_id, redacted=False
            )
            default = await store.export(owner_id, "conversation", stream_id)
            redacted = await store.export(
                owner_id, "conversation", stream_id, redacted=True
            )

            assert raw.redacted is False
            assert default.redacted is False
            assert redacted.redacted is True
            assert raw.stream.character is not None
            assert raw.stream.character.name == "SYNTHETIC-CHARACTER-NAME-196"
            assert raw.stream.character.bundle_version == 4
            assert [step.settings.character_name for step in raw.steps] == [
                "SYNTHETIC-CHARACTER-NAME-196",
                "SYNTHETIC-CHARACTER-NAME-196",
            ]
            assert default.steps[0].components[0].body == "SYNTHETIC-CORE-196"
            assert default.steps[0].settings.character_name == (
                "SYNTHETIC-CHARACTER-NAME-196"
            )
            assert default.stream.character is not None
            assert default.stream.character.name == "SYNTHETIC-CHARACTER-NAME-196"

            raw_kinds = [
                component.kind for step in raw.steps for component in step.components
            ]
            assert set(raw_kinds) == {
                "core_prompt",
                "tone",
                "character_card",
                "personality_expression",
                "memory_recall",
                "conversation_history",
                "tool_definition",
                "tool_call",
                "tool_result",
            }
            assert len(raw_kinds) == 9

            assert redacted.stream.character is not None
            assert redacted.stream.character.name is None
            assert raw.stream.character is not None
            assert redacted.stream.character.id == raw.stream.character.id
            assert (
                redacted.stream.character.bundle_version
                == raw.stream.character.bundle_version
            )
            for raw_step, redacted_step in zip(raw.steps, redacted.steps, strict=True):
                assert redacted_step.settings.character_name is None
                assert (
                    redacted_step.settings.core_prompt_version
                    == raw_step.settings.core_prompt_version
                )
                assert redacted_step.settings.prompt_hash == (
                    raw_step.settings.prompt_hash
                )
                assert redacted_step.settings.character_id == (
                    raw_step.settings.character_id
                )
                assert redacted_step.settings.bundle_version == (
                    raw_step.settings.bundle_version
                )
                assert redacted_step.settings.model == raw_step.settings.model
                assert redacted_step.settings.provider_id == (
                    raw_step.settings.provider_id
                )
                assert redacted_step.settings.provider_key == (
                    raw_step.settings.provider_key
                )
                assert len(redacted_step.components) == len(raw_step.components)
                for raw_component, redacted_component in zip(
                    raw_step.components,
                    redacted_step.components,
                    strict=True,
                ):
                    assert raw_component.body is not None
                    body = redacted_component.body
                    assert isinstance(body, dict)
                    assert set(body) == {"length", "sha256"}
                    assert body["length"] == raw_component.chars
                    expected = hashlib.sha256(
                        _canonical_text(raw_component.body).encode("utf-8")
                    ).hexdigest()
                    assert isinstance(body["sha256"], str)
                    assert body["sha256"] == expected
                    assert re.fullmatch(r"[0-9a-f]{64}", body["sha256"]) is not None

            redacted_json = redacted.model_dump_json()
            for marker in REDACTION_MARKERS:
                assert marker not in redacted_json

            assert _projection(redacted.model_dump(mode="json")) == _projection(
                raw.model_dump(mode="json")
            )

            steps_view = await store.steps(
                owner_id, "conversation", stream_id, include_bodies=True
            )
            assert steps_view.steps[0].components[0].body == "SYNTHETIC-CORE-196"
            assert steps_view.steps[0].settings.character_name == (
                "SYNTHETIC-CHARACTER-NAME-196"
            )
            assert steps_view.stream.character is not None
            assert steps_view.stream.character.name == "SYNTHETIC-CHARACTER-NAME-196"
            detail = await store.step(
                owner_id,
                "conversation",
                stream_id,
                second.id,
                include_bodies=True,
            )
            assert detail.components[2].body == "SYNTHETIC-MAIL-BODY-196"
            assert detail.settings.character_name == "SYNTHETIC-CHARACTER-NAME-196"
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_api_exports_redacted_json_without_raw_bodies(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            other_owner = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            stream_id = uuid4()
            turn_id = uuid4()
            base = datetime(2026, 12, 26, 3, 0, tzinfo=UTC)
            first_components, second_components = _redaction_components(turn_id)
            first = _step(
                owner_id,
                stream_id=stream_id,
                turn_id=turn_id,
                started_at=base,
                character_name="SYNTHETIC-CHARACTER-NAME-196",
                bundle_version=4,
                components=first_components,
            )
            second = _step(
                owner_id,
                stream_id=stream_id,
                turn_id=turn_id,
                started_at=base + timedelta(seconds=1),
                character_name="SYNTHETIC-CHARACTER-NAME-196",
                bundle_version=4,
                outcome="failed",
                error_code="rate_limited",
                components=second_components,
            )
            await store.record(first)
            await store.record(second)
            raw_document = (
                await store.export(owner_id, "conversation", stream_id)
            ).model_dump(mode="json")

            async def authorize(_request: Request) -> UUID:
                return owner_id

            async def authorize_other(_request: Request) -> UUID:
                return other_owner

            app = create_app(authorize=authorize, origin=ORIGIN)
            app.state.context_capture = store
            other_app = create_app(authorize=authorize_other, origin=ORIGIN)
            other_app.state.context_capture = store
            unauthenticated = create_app()

            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN
            ) as client:
                redacted = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export?redacted=true"
                )
                assert redacted.status_code == 200, redacted.text
                assert redacted.headers["cache-control"] == "no-store"
                assert redacted.headers["content-type"].startswith("application/json")
                disposition = redacted.headers["content-disposition"]
                assert re.fullmatch(
                    rf'attachment; filename="context-conversation-{stream_id}-'
                    rf'\d{{8}}-redacted\.json"',
                    disposition,
                )
                for marker in REDACTION_MARKERS:
                    assert marker not in disposition
                    assert marker not in redacted.text
                document = redacted.json()
                assert document["format_version"] == 1
                assert document["redacted"] is True
                assert document["exported_at"].endswith("Z")
                assert document["stream"]["character"]["name"] is None
                for raw_step, redacted_step in zip(
                    raw_document["steps"], document["steps"], strict=True
                ):
                    assert redacted_step["settings"]["character_name"] is None
                    assert len(redacted_step["components"]) == len(
                        raw_step["components"]
                    )
                    for raw_component, redacted_component in zip(
                        raw_step["components"],
                        redacted_step["components"],
                        strict=True,
                    ):
                        assert raw_component["body"] is not None
                        body = redacted_component["body"]
                        assert isinstance(body, dict)
                        assert set(body) == {"length", "sha256"}
                        assert body["length"] == raw_component["chars"]
                        expected = hashlib.sha256(
                            _canonical_text(raw_component["body"]).encode("utf-8")
                        ).hexdigest()
                        assert isinstance(body["sha256"], str)
                        assert body["sha256"] == expected
                        assert re.fullmatch(r"[0-9a-f]{64}", body["sha256"]) is not None
                assert _projection(document) == _projection(raw_document)

                default = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export"
                )
                assert default.status_code == 200
                assert default.json()["redacted"] is False
                assert re.fullmatch(
                    rf'attachment; filename="context-conversation-{stream_id}-'
                    rf'\d{{8}}-raw\.json"',
                    default.headers["content-disposition"],
                )
                assert "SYNTHETIC-CORE-196" in default.text

                explicit_raw = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export?redacted=false"
                )
                assert explicit_raw.status_code == 200
                assert explicit_raw.json()["redacted"] is False
                assert re.fullmatch(
                    rf'attachment; filename="context-conversation-{stream_id}-'
                    rf'\d{{8}}-raw\.json"',
                    explicit_raw.headers["content-disposition"],
                )
                redacted_trace = UUID(redacted.headers["x-trace-id"])
                default_trace = UUID(default.headers["x-trace-id"])
                explicit_trace = UUID(explicit_raw.headers["x-trace-id"])

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=other_app), base_url=ORIGIN
            ) as other_client:
                other_export = await other_client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export?redacted=true"
                )
                assert other_export.status_code == 404
                assert other_export.json()["code"] == "not_found"
                assert other_export.headers["cache-control"] == "no-store"

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=unauthenticated),
                base_url=ORIGIN,
            ) as anonymous:
                anonymous_export = await anonymous.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export?redacted=true"
                )
                assert anonymous_export.status_code == 401
                assert anonymous_export.headers["cache-control"] == "no-store"

            redacted_audits = await _audit_rows(sessions, redacted_trace)
            default_audits = await _audit_rows(sessions, default_trace)
            explicit_audits = await _audit_rows(sessions, explicit_trace)
            audits = [*redacted_audits, *default_audits, *explicit_audits]
            assert len(audits) == 3
            assert [row["target_id"] for row in audits] == [
                f"context_capture:conversation:{stream_id}:redacted",
                f"context_capture:conversation:{stream_id}:raw",
                f"context_capture:conversation:{stream_id}:raw",
            ]
            for row in audits:
                assert row["event"] == "diagnostics.context_exported"
                assert row["outcome"] == "ok"
                assert row["actor_id"] == owner_id
                assert row["status_code"] == 200
                assert row["error_code"] is None
            serialized = _serialized_audit(audits)
            for marker in REDACTION_MARKERS:
                assert marker not in serialized
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_capture_retention_config_rejects_invalid_bounds() -> None:
    assert CaptureRetentionConfig() == CaptureRetentionConfig(
        default_days=7, min_days=1, max_days=30
    )
    for case in (
        {"min_days": 0},
        {"default_days": 0},
        {"max_days": 0},
        {"min_days": 5, "default_days": 4},
        {"default_days": 31},
        {"min_days": 2, "default_days": 1, "max_days": 30},
        {"min_days": 1, "default_days": 7, "max_days": 6},
        {"min_days": True},
        {"default_days": True},
        {"max_days": True},
        {"min_days": "1"},
    ):
        with pytest.raises(ValueError):
            CaptureRetentionConfig(**cast(Any, case))


def test_capture_settings_defaults_legacy_row_and_audit(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)

            default = await store.get_settings(owner_id)
            assert default.model_dump() == {
                "enabled": True,
                "retention_days": 7,
                "default_retention_days": 7,
                "min_retention_days": 1,
                "max_retention_days": 30,
                "version": 0,
                "updated_at": None,
            }

            async with sessions() as session, session.begin():
                await session.execute(
                    insert(settings).values(
                        scope="diagnostics",
                        key="context_capture",
                        value={"enabled": False},
                        schema_version=1,
                        version=3,
                    )
                )
            legacy = await store.get_settings(owner_id)
            assert legacy.enabled is False
            assert legacy.retention_days == 7
            assert legacy.version == 3
            assert legacy.updated_at is not None
            assert await store.enabled(owner_id) is False

            trace_id = uuid4()
            updated = await store.update_settings(
                owner_id,
                enabled=True,
                retention_days=10,
                expected_version=3,
                trace_id=trace_id,
            )
            assert updated.enabled is True
            assert updated.retention_days == 10
            assert updated.default_retention_days == 7
            assert updated.min_retention_days == 1
            assert updated.max_retention_days == 30
            assert updated.version == 4
            assert updated.updated_at is not None
            assert (await store.get_settings(owner_id)).enabled is True

            async with sessions() as session:
                row = (
                    await session.execute(
                        select(settings.c.value, settings.c.version).where(
                            settings.c.scope == "diagnostics",
                            settings.c.key == "context_capture",
                        )
                    )
                ).one()
                assert row.value == {"enabled": True, "retention_days": 10}
                assert row.version == 4
                audit_rows = (
                    (
                        await session.execute(
                            select(auth_audit).where(
                                auth_audit.c.event
                                == "diagnostics.capture_settings_updated"
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
            assert len(audit_rows) == 1
            audit = audit_rows[0]
            assert audit["outcome"] == "ok"
            assert audit["status_code"] == 200
            assert audit["trace_id"] == trace_id
            assert audit["actor_id"] == owner_id
            assert audit["target_id"] == "context_capture"
            assert audit["occurred_at"] is not None
            assert "SYNTHETIC" not in json.dumps(dict(audit), default=str)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_capture_settings_legacy_out_of_bounds_retention_falls_back(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            store = PostgresContextCapture(
                sessions,
                ChatCipher({1: token_bytes(32)}, active_version=1),
                CaptureRetentionConfig(default_days=4, min_days=2, max_days=5),
            )
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(settings).values(
                        scope="diagnostics",
                        key="context_capture",
                        value={"enabled": "yes", "retention_days": 99},
                        schema_version=1,
                        version=2,
                    )
                )
            legacy = await store.get_settings(owner_id)
            assert legacy.enabled is True
            assert legacy.retention_days == 4
            assert legacy.default_retention_days == 4
            assert legacy.min_retention_days == 2
            assert legacy.max_retention_days == 5
            assert legacy.version == 2

            async with sessions() as session, session.begin():
                await session.execute(
                    update(settings)
                    .where(
                        settings.c.scope == "diagnostics",
                        settings.c.key == "context_capture",
                    )
                    .values(value={"enabled": True, "retention_days": True})
                )
            bool_days = await store.get_settings(owner_id)
            assert bool_days.retention_days == 4
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_update_settings_validates_and_keeps_custom_bounds(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            store = PostgresContextCapture(
                sessions,
                ChatCipher({1: token_bytes(32)}, active_version=1),
                CaptureRetentionConfig(default_days=4, min_days=2, max_days=5),
            )
            default = await store.get_settings(owner_id)
            assert default.retention_days == 4
            assert default.default_retention_days == 4
            assert default.min_retention_days == 2
            assert default.max_retention_days == 5

            for kwargs in (
                {"enabled": "yes", "retention_days": 4},
                {"enabled": True, "retention_days": True},
                {"enabled": True, "retention_days": 1},
                {"enabled": True, "retention_days": 6},
                {"enabled": True, "retention_days": 4, "expected_version": -1},
                {"enabled": True, "retention_days": 4, "expected_version": True},
            ):
                with pytest.raises(ContextCaptureInvalid):
                    await store.update_settings(owner_id, **cast(Any, kwargs))

            first = await store.update_settings(
                owner_id, enabled=True, retention_days=5, expected_version=0
            )
            assert first.version == 1
            assert first.retention_days == 5

            with pytest.raises(ContextCaptureConflict):
                await store.update_settings(
                    owner_id,
                    enabled=False,
                    retention_days=2,
                    expected_version=0,
                )

            current = await store.get_settings(owner_id)
            assert current.enabled is True
            assert current.retention_days == 5
            assert current.version == 1
            async with sessions() as session:
                audit_count = await session.scalar(
                    select(func.count())
                    .select_from(auth_audit)
                    .where(auth_audit.c.event == "diagnostics.capture_settings_updated")
                )
            assert audit_count == 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_update_settings_concurrent_first_save_conflicts(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            store = PostgresContextCapture(
                sessions,
                ChatCipher({1: token_bytes(32)}, active_version=1),
            )
            results = await asyncio.gather(
                store.update_settings(
                    owner_id,
                    enabled=True,
                    retention_days=5,
                    expected_version=0,
                ),
                store.update_settings(
                    owner_id,
                    enabled=False,
                    retention_days=3,
                    expected_version=0,
                ),
                return_exceptions=True,
            )
            successes = [
                result for result in results if isinstance(result, CaptureConfigView)
            ]
            conflicts = [
                result
                for result in results
                if isinstance(result, ContextCaptureConflict)
            ]
            assert len(successes) >= 1
            assert successes[0].version == 1
            assert len(successes) + len(conflicts) == len(results)
            for result in results:
                assert not isinstance(result, ContextCaptureUnavailable)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_capture_toggle_applies_to_next_request_without_restart(
    postgres_dsn: str, tmp_path
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=3, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            chat = PostgresChat(sessions, cipher)
            conversation = await chat.ensure_owner_conversation(owner_id)
            store = PostgresContextCapture(sessions, cipher)
            gateway = LLMGateway(
                MockLLMProvider(model=MODEL, deltas=("확인 응답입니다.",)),
                slot_store=LLMSlotStore.initialize(
                    tmp_path / "slot", subscription_id=owner_id
                ),
                timeout_seconds=2,
                capture=store,
                provider_id=uuid4(),
                provider_key="synthetic-provider",
            )
            worker = ChatWorker(chat, MainAgent(gateway, MODEL), owner_id)

            off = await store.update_settings(owner_id, enabled=False, retention_days=7)
            assert off.enabled is False
            await chat.submit(owner_id, uuid4(), "SYNTHETIC-OFF-REQUEST", uuid4())
            assert await worker.tick() is True
            assert (await store.streams(owner_id)).items == []

            on = await store.update_settings(owner_id, enabled=True, retention_days=7)
            assert on.enabled is True
            await chat.submit(owner_id, uuid4(), "SYNTHETIC-ON-REQUEST", uuid4())
            assert await worker.tick() is True
            page = await store.streams(owner_id)
            assert len(page.items) == 1
            assert page.items[0].stream_id == conversation.id
            assert page.items[0].step_count == 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_cleanup_expired_uses_updated_retention_and_scrubs(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=3, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            other_owner = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
            old_step = _step(owner_id, started_at=now - timedelta(days=4))
            fresh_step = _step(
                owner_id,
                started_at=now - timedelta(days=1),
                memory_ids=(uuid4(),),
            )
            for item in (old_step, fresh_step):
                await store.record(item)

            assert await store.cleanup_expired(owner_id, now) == 0
            assert await store.cleanup_expired(other_owner, now) == 0
            assert len((await store.streams(owner_id)).items) == 2

            updated = await store.update_settings(
                owner_id, enabled=False, retention_days=3
            )
            assert updated.retention_days == 3
            assert await store.cleanup_expired(owner_id, now) == 1

            async with sessions() as session:
                rows = (
                    (
                        await session.execute(
                            select(context_capture).where(
                                context_capture.c.owner_id == owner_id
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
            by_id = {row["id"]: row for row in rows}
            deleted = by_id[old_step.id]
            assert deleted["deleted_at"] == now
            assert deleted["components_cipher"] == b""
            assert deleted["recalled_memory_ids"] == []
            fresh = by_id[fresh_step.id]
            assert fresh["deleted_at"] is None
            assert fresh["components_cipher"] != b""
            assert fresh["recalled_memory_ids"] != []

            page = await store.streams(owner_id)
            assert [item.stream_id for item in page.items] == [fresh_step.stream_id]
            with pytest.raises(ContextCaptureMissing):
                await store.export(owner_id, "conversation", old_step.stream_id)
            with pytest.raises(ContextCaptureMissing):
                await store.steps(owner_id, "conversation", old_step.stream_id)
            assert (await store.streams(other_owner)).items == []
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_cleanup_expired_writes_tombstones_for_expired_captures_only(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
            expired_character = _step(
                owner_id,
                started_at=now - timedelta(days=4),
                character_name="Aria",
            )
            expired_shared = _step(
                owner_id,
                started_at=now - timedelta(days=4, seconds=1),
                character_name=None,
                bundle_version=None,
            )
            active_character = _step(
                owner_id,
                started_at=now - timedelta(days=1),
                character_name="Aria",
            )
            for item in (expired_character, expired_shared, active_character):
                await store.record(item)
            await store.update_settings(owner_id, enabled=True, retention_days=3)
            assert await store.cleanup_expired(owner_id, now) == 2

            tombstones = await _capture_tombstones(
                sessions,
                [
                    expired_character.id,
                    expired_shared.id,
                    active_character.id,
                ],
            )
            assert set(tombstones) == {expired_character.id, expired_shared.id}
            assert tombstones[expired_character.id]["scope_kind"] == "character"
            assert tombstones[expired_shared.id]["scope_kind"] == "owner_shared"
            for step_id in (expired_character.id, expired_shared.id):
                assert tombstones[step_id]["propagation_state"] == "propagated"
                assert tombstones[step_id]["deleted_at"] == now
                assert tombstones[step_id]["version"] == 1
            assert active_character.id not in tombstones
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_storage_summary_counts_active_owner_captures_only(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=3, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            other_owner = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            base = datetime(2026, 12, 26, 1, 0, tzinfo=UTC)
            first = _step(owner_id, started_at=base)
            second = _step(owner_id, started_at=base + timedelta(hours=1))
            deleted = _step(owner_id, started_at=base - timedelta(days=2))
            for item in (first, second, deleted):
                await store.record(item)
            await store.delete_all(
                owner_id,
                now=base + timedelta(hours=2),
            )
            # The above deletes all owner captures; record fresh ones afterwards.
            third = _step(owner_id, started_at=base + timedelta(hours=3))
            fourth = _step(owner_id, started_at=base + timedelta(hours=4))
            await store.record(third)
            await store.record(fourth)

            async with sessions() as session:
                rows = (
                    (
                        await session.execute(
                            select(context_capture.c.components_cipher).where(
                                context_capture.c.owner_id == owner_id,
                                context_capture.c.deleted_at.is_(None),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            summary = await store.storage_summary(owner_id)
            assert summary.capture_count == 2
            assert summary.total_bytes == sum(len(value) for value in rows)
            assert summary.oldest_captured_at == base + timedelta(hours=3)
            other_summary = await store.storage_summary(other_owner)
            assert other_summary.capture_count == 0
            assert other_summary.total_bytes == 0
            assert other_summary.oldest_captured_at is None

            await store.cleanup_expired(owner_id, base + timedelta(days=30))
            empty = await store.storage_summary(owner_id)
            assert empty.capture_count == 0
            assert empty.total_bytes == 0
            assert empty.oldest_captured_at is None
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_api_capture_settings_summary_delete_and_audit(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            other_owner = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            base = datetime(2026, 12, 26, 1, 0, tzinfo=UTC)
            first = _step(
                owner_id,
                started_at=base,
                components=_components(
                    uuid4(),
                    [
                        (
                            "messages",
                            "conversation_history",
                            "SYNTHETIC-CAPTURE-SECRET-197",
                            {"turn_id": str(uuid4()), "message_index": 0},
                        )
                    ],
                ),
            )
            second = _step(owner_id, started_at=base + timedelta(seconds=1))
            for item in (first, second):
                await store.record(item)
            async with sessions() as session:
                owner_rows = (
                    (
                        await session.execute(
                            select(
                                context_capture.c.id,
                                context_capture.c.components_cipher,
                            ).where(
                                context_capture.c.owner_id == owner_id,
                                context_capture.c.deleted_at.is_(None),
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
            expected_bytes = sum(len(row["components_cipher"]) for row in owner_rows)

            async def authorize(_request: Request) -> UUID:
                return owner_id

            async def authorize_other(_request: Request) -> UUID:
                return other_owner

            app = create_app(authorize=authorize, origin=ORIGIN)
            app.state.context_capture = store
            other_app = create_app(authorize=authorize_other, origin=ORIGIN)
            other_app.state.context_capture = store
            unauthenticated = create_app()

            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN
            ) as client:
                settings_response = await client.get(
                    "/api/v1/diagnostics/context/settings"
                )
                assert settings_response.status_code == 200, settings_response.text
                assert settings_response.json() == {
                    "enabled": True,
                    "retention_days": 7,
                    "default_retention_days": 7,
                    "min_retention_days": 1,
                    "max_retention_days": 30,
                    "version": 0,
                    "updated_at": None,
                }

                no_origin = await client.put(
                    "/api/v1/diagnostics/context/settings",
                    json={"enabled": False, "retention_days": 5},
                )
                assert no_origin.status_code == 403
                assert no_origin.json()["code"] == "origin_denied"

                updated = await client.put(
                    "/api/v1/diagnostics/context/settings",
                    json={
                        "enabled": False,
                        "retention_days": 5,
                        "expected_version": 0,
                    },
                    headers={"Origin": ORIGIN},
                )
                assert updated.status_code == 200, updated.text
                updated_body = updated.json()
                assert updated_body["enabled"] is False
                assert updated_body["retention_days"] == 5
                assert updated_body["version"] == 1
                assert updated_body["updated_at"] is not None

                stale = await client.put(
                    "/api/v1/diagnostics/context/settings",
                    json={
                        "enabled": True,
                        "retention_days": 5,
                        "expected_version": 0,
                    },
                    headers={"Origin": ORIGIN},
                )
                assert stale.status_code == 409
                assert stale.json()["code"] == "context_capture_version_conflict"

                for invalid_days in (0, 31):
                    invalid = await client.put(
                        "/api/v1/diagnostics/context/settings",
                        json={"enabled": True, "retention_days": invalid_days},
                        headers={"Origin": ORIGIN},
                    )
                    assert invalid.status_code == 422
                    assert invalid.json()["code"] == "invalid_request"

                extra = await client.put(
                    "/api/v1/diagnostics/context/settings",
                    json={
                        "enabled": True,
                        "retention_days": 5,
                        "unexpected": True,
                    },
                    headers={"Origin": ORIGIN},
                )
                assert extra.status_code == 422
                assert extra.json()["code"] == "invalid_request"

                summary = await client.get("/api/v1/diagnostics/context/summary")
                assert summary.status_code == 200, summary.text
                summary_body = summary.json()
                assert summary_body["capture_count"] == 2
                assert summary_body["total_bytes"] == expected_bytes
                assert summary_body["oldest_captured_at"].startswith(
                    "2026-12-26T01:00:00"
                )

                no_origin_delete = await client.delete(
                    "/api/v1/diagnostics/context/captures"
                )
                assert no_origin_delete.status_code == 403
                assert no_origin_delete.json()["code"] == "origin_denied"

                deleted = await client.delete(
                    "/api/v1/diagnostics/context/captures",
                    headers={"Origin": ORIGIN},
                )
                assert deleted.status_code == 200, deleted.text
                assert deleted.json() == {"deleted_count": 2}
                delete_trace_id = UUID(deleted.headers["x-trace-id"])

                streams = await client.get("/api/v1/diagnostics/context/streams")
                assert streams.json()["items"] == []
                export = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{first.stream_id}/export"
                )
                assert export.status_code == 404
                assert export.json()["code"] == "not_found"
                empty_summary = await client.get("/api/v1/diagnostics/context/summary")
                assert empty_summary.json() == {
                    "capture_count": 0,
                    "total_bytes": 0,
                    "oldest_captured_at": None,
                }
                again = await client.delete(
                    "/api/v1/diagnostics/context/captures",
                    headers={"Origin": ORIGIN},
                )
                assert again.status_code == 200
                assert again.json() == {"deleted_count": 0}

                async with sessions() as session:
                    deleted_rows = (
                        (
                            await session.execute(
                                select(context_capture).where(
                                    context_capture.c.owner_id == owner_id
                                )
                            )
                        )
                        .mappings()
                        .all()
                    )
                assert len(deleted_rows) == 2
                for row in deleted_rows:
                    assert row["deleted_at"] is not None
                    assert row["components_cipher"] == b""
                    assert row["recalled_memory_ids"] == []

                async with sessions() as session:
                    audit_rows = (
                        (
                            await session.execute(
                                select(auth_audit).order_by(auth_audit.c.id)
                            )
                        )
                        .mappings()
                        .all()
                    )
                settings_audits = [
                    row
                    for row in audit_rows
                    if row["event"] == "diagnostics.capture_settings_updated"
                ]
                delete_audits = [
                    row
                    for row in audit_rows
                    if row["event"] == "diagnostics.captures_deleted_all"
                ]
                assert len(settings_audits) == 1
                assert len(delete_audits) == 2
                settings_audit = settings_audits[0]
                assert settings_audit["outcome"] == "ok"
                assert settings_audit["status_code"] == 200
                assert settings_audit["target_id"] == "context_capture"
                assert settings_audit["actor_id"] == owner_id
                assert settings_audit["trace_id"] == UUID(updated.headers["x-trace-id"])
                assert delete_audits[0]["outcome"] == "ok"
                assert delete_audits[0]["status_code"] == 200
                assert delete_audits[0]["target_id"] == "context_capture"
                assert delete_audits[0]["actor_id"] == owner_id
                assert delete_audits[0]["trace_id"] == delete_trace_id
                audit_dump = json.dumps([dict(row) for row in audit_rows], default=str)
                assert "SYNTHETIC-CAPTURE-SECRET-197" not in audit_dump
                assert "SYNTHETIC-" not in audit_dump

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=other_app),
                base_url=ORIGIN,
            ) as other_client:
                other_summary = await other_client.get(
                    "/api/v1/diagnostics/context/summary"
                )
                assert other_summary.status_code == 200
                assert other_summary.json() == {
                    "capture_count": 0,
                    "total_bytes": 0,
                    "oldest_captured_at": None,
                }
                other_streams = await other_client.get(
                    "/api/v1/diagnostics/context/streams"
                )
                assert other_streams.json()["items"] == []
                other_delete = await other_client.delete(
                    "/api/v1/diagnostics/context/captures",
                    headers={"Origin": ORIGIN},
                )
                assert other_delete.status_code == 200
                assert other_delete.json() == {"deleted_count": 0}

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=unauthenticated),
                base_url=ORIGIN,
            ) as anonymous:
                assert (
                    await anonymous.get("/api/v1/diagnostics/context/settings")
                ).status_code == 401
                assert (
                    await anonymous.get("/api/v1/diagnostics/context/summary")
                ).status_code == 401
                assert (
                    await anonymous.put(
                        "/api/v1/diagnostics/context/settings",
                        json={"enabled": True, "retention_days": 7},
                        headers={"Origin": ORIGIN},
                    )
                ).status_code == 401
                assert (
                    await anonymous.delete(
                        "/api/v1/diagnostics/context/captures",
                        headers={"Origin": ORIGIN},
                    )
                ).status_code == 401
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_delete_all_writes_tombstones_for_all_soft_deleted_captures(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            other_owner = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            base = datetime(2026, 12, 27, 13, 0, tzinfo=UTC)
            character_step = _step(owner_id, started_at=base, character_name="Aria")
            shared_step = _step(
                owner_id,
                started_at=base + timedelta(seconds=1),
                character_name=None,
                bundle_version=None,
            )
            for item in (character_step, shared_step):
                await store.record(item)

            other_result = await store.delete_all(
                other_owner, now=base + timedelta(minutes=1)
            )
            assert other_result.deleted_count == 0
            assert (
                await _capture_tombstones(sessions, [character_step.id, shared_step.id])
                == {}
            )
            state = await _capture_state(sessions, owner_id)
            _assert_intact(state, character_step.id)
            _assert_intact(state, shared_step.id)

            deleted_at = base + timedelta(minutes=5)
            result = await store.delete_all(owner_id, now=deleted_at)
            assert result.deleted_count == 2

            tombstones = await _capture_tombstones(
                sessions,
                [character_step.id, shared_step.id],
            )
            assert set(tombstones) == {character_step.id, shared_step.id}
            assert tombstones[character_step.id]["scope_kind"] == "character"
            assert tombstones[shared_step.id]["scope_kind"] == "owner_shared"
            for step_id in (character_step.id, shared_step.id):
                assert tombstones[step_id]["propagation_state"] == "propagated"
                assert tombstones[step_id]["deleted_at"] == deleted_at
                assert tombstones[step_id]["version"] == 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_delete_conversation_soft_deletes_its_captures_and_keeps_others(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            chat = PostgresChat(sessions, cipher)
            target = await chat.ensure_owner_conversation(owner_id)
            other_conversation_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(conversation_table).values(
                        id=other_conversation_id,
                        owner_id=owner_id,
                        persona_id=target.persona_id,
                        active=False,
                    )
                )
            now = datetime(2026, 12, 26, 4, 0, tzinfo=UTC)
            base = now - timedelta(minutes=10)
            target_character_step = _step(
                owner_id,
                stream_id=target.id,
                turn_id=uuid4(),
                started_at=base,
                character_name="Aria",
            )
            target_shared_step = _step(
                owner_id,
                stream_id=target.id,
                turn_id=uuid4(),
                started_at=base + timedelta(seconds=1),
                character_name=None,
                bundle_version=None,
            )
            other_conversation_step = _step(
                owner_id,
                stream_id=other_conversation_id,
                started_at=base + timedelta(seconds=2),
            )
            agentic_step = _step(
                owner_id,
                stream_kind="agentic_task_run",
                stream_id=target.id,
                turn_id=target_character_step.turn_id,
                started_at=base + timedelta(seconds=3),
            )
            for item in (
                target_character_step,
                target_shared_step,
                other_conversation_step,
                agentic_step,
            ):
                await store.record(item)

            await chat.delete_conversation(owner_id, target.id, now)

            state = await _capture_state(sessions, owner_id)
            _assert_soft_deleted(state, target_character_step.id, now)
            _assert_soft_deleted(state, target_shared_step.id, now)
            _assert_intact(state, other_conversation_step.id)
            _assert_intact(state, agentic_step.id)

            tombstones = await _capture_tombstones(
                sessions,
                [target_character_step.id, target_shared_step.id],
            )
            assert set(tombstones) == {
                target_character_step.id,
                target_shared_step.id,
            }
            assert tombstones[target_character_step.id]["scope_kind"] == "character"
            assert tombstones[target_shared_step.id]["scope_kind"] == "owner_shared"
            for item in tombstones.values():
                assert item["propagation_state"] == "propagated"
                assert item["deleted_at"] == now
                assert item["version"] == 1
            assert (
                await _capture_tombstones(
                    sessions,
                    [other_conversation_step.id, agentic_step.id],
                )
                == {}
            )

            streams = await store.streams(owner_id, kind="conversation")
            assert [item.stream_id for item in streams.items] == [other_conversation_id]
            with pytest.raises(ContextCaptureMissing):
                await store.steps(owner_id, "conversation", target.id)
            with pytest.raises(ContextCaptureMissing):
                await store.step(
                    owner_id,
                    "conversation",
                    target.id,
                    target_character_step.id,
                )
            with pytest.raises(ContextCaptureMissing):
                await store.export(owner_id, "conversation", target.id)
            kept_steps = await store.steps(
                owner_id, "conversation", other_conversation_id
            )
            assert [item.id for item in kept_steps.steps] == [
                other_conversation_step.id
            ]
            agentic_steps = await store.steps(owner_id, "agentic_task_run", target.id)
            assert [item.id for item in agentic_steps.steps] == [agentic_step.id]

            app = _capture_app(store, owner_id)
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
            ) as client:
                listed = await client.get(
                    "/api/v1/diagnostics/context/streams?kind=conversation"
                )
                assert listed.status_code == 200, listed.text
                assert [item["stream_id"] for item in listed.json()["items"]] == [
                    str(other_conversation_id)
                ]
                deleted_steps = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{target.id}/steps"
                )
                assert deleted_steps.status_code == 404
                deleted_export = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{target.id}/export"
                )
                assert deleted_export.status_code == 404
                kept_response = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{other_conversation_id}/steps"
                )
                assert kept_response.status_code == 200
                assert [item["id"] for item in kept_response.json()["steps"]] == [
                    str(other_conversation_step.id)
                ]

            other_app = _capture_app(store, uuid4())
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=other_app), base_url=ORIGIN
            ) as other_client:
                other_list = await other_client.get(
                    "/api/v1/diagnostics/context/streams"
                )
                assert other_list.status_code == 200
                assert other_list.json()["items"] == []
                other_steps = await other_client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{other_conversation_id}/steps"
                )
                assert other_steps.status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_api_capture_settings_respects_custom_retention_bounds(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=3, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            store = PostgresContextCapture(
                sessions,
                ChatCipher({1: token_bytes(32)}, active_version=1),
                CaptureRetentionConfig(default_days=4, min_days=2, max_days=5),
            )

            async def authorize(_request: Request) -> UUID:
                return owner_id

            app = create_app(authorize=authorize, origin=ORIGIN)
            app.state.context_capture = store
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
            ) as client:
                settings_response = await client.get(
                    "/api/v1/diagnostics/context/settings"
                )
                assert settings_response.status_code == 200
                body = settings_response.json()
                assert body["retention_days"] == 4
                assert body["default_retention_days"] == 4
                assert body["min_retention_days"] == 2
                assert body["max_retention_days"] == 5
                for invalid_days in (1, 6):
                    invalid = await client.put(
                        "/api/v1/diagnostics/context/settings",
                        json={"enabled": True, "retention_days": invalid_days},
                        headers={"Origin": ORIGIN},
                    )
                    assert invalid.status_code == 422
                    assert invalid.json()["code"] == "invalid_request"
                accepted = await client.put(
                    "/api/v1/diagnostics/context/settings",
                    json={
                        "enabled": True,
                        "retention_days": 5,
                        "expected_version": 0,
                    },
                    headers={"Origin": ORIGIN},
                )
                assert accepted.status_code == 200
                assert accepted.json()["retention_days"] == 5
                assert accepted.json()["version"] == 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_cleanup_expired_soft_deletes_captures_for_expired_turns_only(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            chat = PostgresChat(sessions, cipher)
            conversation = await chat.ensure_owner_conversation(owner_id)

            expired_turn = await chat.submit(
                owner_id, uuid4(), "SYNTHETIC-EXPIRED", uuid4()
            )
            expired_claim = await chat.claim(owner_id, uuid4())
            assert expired_claim is not None
            await chat.finish(expired_claim, "chat.completed", reply="expired reply")

            kept_turn = await chat.submit(owner_id, uuid4(), "SYNTHETIC-KEPT", uuid4())
            kept_claim = await chat.claim(owner_id, uuid4())
            assert kept_claim is not None
            await chat.finish(kept_claim, "chat.completed", reply="kept reply")

            now = datetime(2026, 12, 26, 5, 0, tzinfo=UTC)
            async with sessions() as session, session.begin():
                await session.execute(
                    update(message)
                    .where(message.c.turn_id == expired_turn.id)
                    .values(expires_at=now - timedelta(minutes=1))
                )
                await session.execute(
                    update(message)
                    .where(message.c.turn_id == kept_turn.id)
                    .values(expires_at=now + timedelta(days=1))
                )
            base = now - timedelta(minutes=10)
            expired_first = _step(
                owner_id,
                stream_id=conversation.id,
                turn_id=expired_turn.id,
                started_at=base,
            )
            expired_second = _step(
                owner_id,
                stream_id=conversation.id,
                turn_id=expired_turn.id,
                started_at=base + timedelta(seconds=1),
                character_name=None,
                bundle_version=None,
            )
            kept_step = _step(
                owner_id,
                stream_id=conversation.id,
                turn_id=kept_turn.id,
                started_at=base + timedelta(seconds=2),
            )
            agentic_step = _step(
                owner_id,
                stream_kind="agentic_task_run",
                stream_id=conversation.id,
                turn_id=expired_turn.id,
                started_at=base + timedelta(seconds=3),
            )
            for item in (
                expired_first,
                expired_second,
                kept_step,
                agentic_step,
            ):
                await store.record(item)

            result = await chat.cleanup_expired(owner_id, now)
            assert result.messages_expired == 2

            state = await _capture_state(sessions, owner_id)
            _assert_soft_deleted(state, expired_first.id, now)
            _assert_soft_deleted(state, expired_second.id, now)
            _assert_intact(state, kept_step.id)
            _assert_intact(state, agentic_step.id)

            tombstones = await _capture_tombstones(
                sessions, [expired_first.id, expired_second.id]
            )
            assert set(tombstones) == {expired_first.id, expired_second.id}
            assert tombstones[expired_first.id]["scope_kind"] == "character"
            assert tombstones[expired_second.id]["scope_kind"] == "owner_shared"
            for item in tombstones.values():
                assert item["propagation_state"] == "propagated"
                assert item["deleted_at"] == now
                assert item["version"] == 1
            assert (
                await _capture_tombstones(
                    sessions,
                    [kept_step.id, agentic_step.id],
                )
                == {}
            )

            steps = await store.steps(owner_id, "conversation", conversation.id)
            assert [item.id for item in steps.steps] == [kept_step.id]
            with pytest.raises(ContextCaptureMissing):
                await store.step(
                    owner_id,
                    "conversation",
                    conversation.id,
                    expired_first.id,
                )
            agentic_steps = await store.steps(
                owner_id, "agentic_task_run", conversation.id
            )
            assert [item.id for item in agentic_steps.steps] == [agentic_step.id]

            app = _capture_app(store, owner_id)
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
            ) as client:
                listed = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{conversation.id}/steps"
                )
                assert listed.status_code == 200, listed.text
                assert [item["id"] for item in listed.json()["steps"]] == [
                    str(kept_step.id)
                ]
                deleted_detail = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{conversation.id}/steps/{expired_first.id}"
                )
                assert deleted_detail.status_code == 404
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_connection_preserves_context_capture_invalid(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            store = PostgresContextCapture(
                sessions,
                ChatCipher({1: token_bytes(32)}, active_version=1),
            )
            with pytest.raises(ContextCaptureInvalid):
                async with store._connection():
                    raise ContextCaptureInvalid("invalid")
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_memory_delete_shared_soft_deletes_recalled_and_empty_list_captures(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            now = datetime(2026, 12, 26, 6, 0, tzinfo=UTC)
            memory_engine = MemoryEngine(
                PostgresMemoryStore(sessions, cipher), clock=lambda: now
            )
            created = await memory_engine.apply(
                owner_id,
                MemoryProposal(
                    type="semantic",
                    area="personal",
                    scope_kind="owner_shared",
                    content="Synthetic shared memory.",
                    sources=(MemorySource(source_kind="manual"),),
                ),
                actor="user",
                now=now,
            )
            assert created.applied and created.memory is not None
            memory_id = created.memory.id
            base = now - timedelta(minutes=10)
            explicit_character = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base,
                character_name="Aria",
                memory_ids=(memory_id,),
            )
            explicit_shared = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=1),
                character_name=None,
                bundle_version=None,
                memory_ids=(memory_id,),
            )
            empty_character = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=2),
                character_name="Aria",
                memory_ids=(),
            )
            empty_shared = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=3),
                character_name=None,
                bundle_version=None,
                memory_ids=(),
            )
            agentic_recall = _step(
                owner_id,
                stream_kind="agentic_task_run",
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=4),
                memory_ids=(memory_id,),
            )
            explicit_other_memory = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=5),
                character_name="Aria",
                memory_ids=(uuid4(),),
            )
            for item in (
                explicit_character,
                explicit_shared,
                empty_character,
                empty_shared,
                agentic_recall,
                explicit_other_memory,
            ):
                await store.record(item)

            delete_now = now + timedelta(seconds=1)
            deleted = await memory_engine.apply(
                owner_id,
                MemoryProposal(
                    op="delete",
                    type="semantic",
                    area="personal",
                    scope_kind="owner_shared",
                    existing_id=memory_id,
                    expected_version=created.memory.version,
                ),
                actor="user",
                now=delete_now,
            )
            assert deleted.applied is True

            state = await _capture_state(sessions, owner_id)
            for item in (
                explicit_character,
                explicit_shared,
                empty_character,
                empty_shared,
                agentic_recall,
            ):
                _assert_soft_deleted(state, item.id, delete_now)
            _assert_intact(state, explicit_other_memory.id)

            deleted_ids = [
                explicit_character.id,
                explicit_shared.id,
                empty_character.id,
                empty_shared.id,
                agentic_recall.id,
            ]
            tombstones = await _capture_tombstones(sessions, deleted_ids)
            assert set(tombstones) == set(deleted_ids)
            expected_scopes = {
                explicit_character.id: "character",
                explicit_shared.id: "owner_shared",
                empty_character.id: "character",
                empty_shared.id: "owner_shared",
                agentic_recall.id: "character",
            }
            for step_id, scope_kind in expected_scopes.items():
                assert tombstones[step_id]["scope_kind"] == scope_kind
                assert tombstones[step_id]["propagation_state"] == "propagated"
                assert tombstones[step_id]["deleted_at"] == delete_now
                assert tombstones[step_id]["version"] == 1
            assert (
                await _capture_tombstones(
                    sessions,
                    [explicit_other_memory.id],
                )
                == {}
            )

            with pytest.raises(ContextCaptureMissing):
                await store.steps(owner_id, "conversation", explicit_shared.stream_id)
            with pytest.raises(ContextCaptureMissing):
                await store.steps(
                    owner_id, "agentic_task_run", agentic_recall.stream_id
                )
            kept = await store.step(
                owner_id,
                "conversation",
                explicit_other_memory.stream_id,
                explicit_other_memory.id,
            )
            assert kept.id == explicit_other_memory.id
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_memory_delete_character_soft_deletes_recalled_and_same_character_empty_captures(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            persona_id = uuid4()
            character_id = uuid4()
            other_character_id = uuid4()
            await _insert_owner(sessions, owner_id)
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(persona).values(
                        id=persona_id,
                        owner_id=owner_id,
                        name="Main",
                        core_version=1,
                    )
                )
                await session.execute(
                    insert(persona_traits).values(persona_id=persona_id, tone="concise")
                )
                await session.execute(
                    insert(character_bundle).values(
                        id=character_id,
                        owner_id=owner_id,
                        persona_id=persona_id,
                        name="Main",
                        model_id="hanaka-haru",
                        rig_path="/models/hanaka-haru/rig.json",
                    )
                )
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            now = datetime(2026, 12, 26, 7, 0, tzinfo=UTC)
            memory_engine = MemoryEngine(
                PostgresMemoryStore(sessions, cipher), clock=lambda: now
            )
            created = await memory_engine.apply(
                owner_id,
                MemoryProposal(
                    type="relational",
                    area="self",
                    scope_kind="character",
                    character_id=character_id,
                    content="Character prefers synthetic quiet.",
                    sources=(MemorySource(source_kind="manual"),),
                ),
                actor="user",
                now=now,
            )
            assert created.applied and created.memory is not None
            memory_id = created.memory.id
            base = now - timedelta(minutes=10)
            explicit_matching = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base,
                character_id=character_id,
                character_name="Aria",
                memory_ids=(memory_id,),
            )
            explicit_other_character = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=1),
                character_id=other_character_id,
                character_name="Other",
                memory_ids=(memory_id,),
            )
            explicit_no_character = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=2),
                character_name=None,
                bundle_version=None,
                memory_ids=(memory_id,),
            )
            empty_matching = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=3),
                character_id=character_id,
                character_name="Aria",
                memory_ids=(),
            )
            empty_other_character = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=4),
                character_id=other_character_id,
                character_name="Other",
                memory_ids=(),
            )
            empty_no_character = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=5),
                character_name=None,
                bundle_version=None,
                memory_ids=(),
            )
            explicit_non_matching = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=6),
                character_id=character_id,
                character_name="Aria",
                memory_ids=(uuid4(),),
            )
            for item in (
                explicit_matching,
                explicit_other_character,
                explicit_no_character,
                empty_matching,
                empty_other_character,
                empty_no_character,
                explicit_non_matching,
            ):
                await store.record(item)

            delete_now = now + timedelta(seconds=1)
            deleted = await memory_engine.apply(
                owner_id,
                MemoryProposal(
                    op="delete",
                    type="relational",
                    area="self",
                    scope_kind="character",
                    character_id=character_id,
                    existing_id=memory_id,
                    expected_version=created.memory.version,
                ),
                actor="user",
                now=delete_now,
            )
            assert deleted.applied is True

            state = await _capture_state(sessions, owner_id)
            for item in (
                explicit_matching,
                explicit_other_character,
                explicit_no_character,
                empty_matching,
            ):
                _assert_soft_deleted(state, item.id, delete_now)
            for item in (
                empty_other_character,
                empty_no_character,
                explicit_non_matching,
            ):
                _assert_intact(state, item.id)

            deleted_ids = [
                explicit_matching.id,
                explicit_other_character.id,
                explicit_no_character.id,
                empty_matching.id,
            ]
            tombstones = await _capture_tombstones(sessions, deleted_ids)
            assert set(tombstones) == set(deleted_ids)
            expected_scopes = {
                explicit_matching.id: "character",
                explicit_other_character.id: "character",
                explicit_no_character.id: "owner_shared",
                empty_matching.id: "character",
            }
            for step_id, scope_kind in expected_scopes.items():
                assert tombstones[step_id]["scope_kind"] == scope_kind
                assert tombstones[step_id]["propagation_state"] == "propagated"
                assert tombstones[step_id]["deleted_at"] == delete_now
                assert tombstones[step_id]["version"] == 1
            assert (
                await _capture_tombstones(
                    sessions,
                    [
                        empty_other_character.id,
                        empty_no_character.id,
                        explicit_non_matching.id,
                    ],
                )
                == {}
            )

            with pytest.raises(ContextCaptureMissing):
                await store.step(
                    owner_id,
                    "conversation",
                    explicit_matching.stream_id,
                    explicit_matching.id,
                )
            kept = await store.step(
                owner_id,
                "conversation",
                explicit_non_matching.stream_id,
                explicit_non_matching.id,
            )
            assert kept.id == explicit_non_matching.id
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_capture_soft_delete_helpers_are_idempotent_and_handle_empty_turns(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            base = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
            stream_id = uuid4()
            step = _step(
                owner_id,
                stream_id=stream_id,
                turn_id=uuid4(),
                started_at=base,
            )
            shared_step = _step(
                owner_id,
                stream_id=uuid4(),
                turn_id=uuid4(),
                started_at=base + timedelta(seconds=1),
                character_name=None,
                bundle_version=None,
            )
            await store.record(step)
            await store.record(shared_step)
            first_now = base + timedelta(minutes=1)
            second_now = base + timedelta(minutes=2)
            async with sessions() as session, session.begin():
                assert (
                    await soft_delete_captures_for_conversation(
                        session,
                        owner_id=uuid4(),
                        conversation_id=stream_id,
                        now=first_now,
                    )
                    == 0
                )
                assert (
                    await soft_delete_captures_for_memory(
                        session,
                        owner_id=uuid4(),
                        memory_id=uuid4(),
                        scope_kind="owner_shared",
                        character_id=None,
                        now=first_now,
                    )
                    == 0
                )
                assert (
                    await soft_delete_captures_for_memory(
                        session,
                        owner_id=owner_id,
                        memory_id=uuid4(),
                        scope_kind="character",
                        character_id=None,
                        now=first_now,
                    )
                    == 0
                )
                assert (
                    await soft_delete_captures_for_conversation(
                        session,
                        owner_id=owner_id,
                        conversation_id=stream_id,
                        now=first_now,
                    )
                    == 1
                )
                assert (
                    await soft_delete_captures_for_conversation(
                        session,
                        owner_id=owner_id,
                        conversation_id=stream_id,
                        now=second_now,
                    )
                    == 0
                )
                assert (
                    await soft_delete_captures_for_turns(
                        session,
                        owner_id=owner_id,
                        turn_ids=[],
                        now=second_now,
                    )
                    == 0
                )
            state = await _capture_state(sessions, owner_id)
            _assert_soft_deleted(state, step.id, first_now)
            _assert_intact(state, shared_step.id)
            tombstones = await _capture_tombstones(sessions, [step.id, shared_step.id])
            assert set(tombstones) == {step.id}
            assert tombstones[step.id]["deleted_at"] == first_now
            assert tombstones[step.id]["scope_kind"] == "character"
            assert tombstones[step.id]["propagation_state"] == "propagated"
            async with sessions() as session, session.begin():
                with pytest.raises(ValueError):
                    await soft_delete_captures_for_memory(
                        session,
                        owner_id=owner_id,
                        memory_id=uuid4(),
                        scope_kind="unsupported",
                        character_id=None,
                        now=second_now,
                    )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_soft_delete_captures_clears_recalled_memory_ids(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            base = datetime(2026, 12, 26, 8, 30, tzinfo=UTC)
            conversation_step = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base,
                memory_ids=(uuid4(),),
            )
            memory_step = _step(
                owner_id,
                stream_id=uuid4(),
                started_at=base + timedelta(seconds=1),
                memory_ids=(uuid4(),),
            )
            await store.record(conversation_step)
            await store.record(memory_step)

            now = base + timedelta(minutes=1)
            async with sessions() as session, session.begin():
                assert (
                    await soft_delete_captures_for_conversation(
                        session,
                        owner_id=owner_id,
                        conversation_id=conversation_step.stream_id,
                        now=now,
                    )
                    == 1
                )
                assert (
                    await soft_delete_captures_for_memory(
                        session,
                        owner_id=owner_id,
                        memory_id=memory_step.recalled_memory_ids[0],
                        scope_kind="character",
                        character_id=memory_step.character_id,
                        now=now,
                    )
                    == 1
                )

            async with sessions() as session:
                rows = (
                    (
                        await session.execute(
                            select(
                                context_capture.c.id,
                                context_capture.c.deleted_at,
                                context_capture.c.components_cipher,
                                context_capture.c.recalled_memory_ids,
                            ).where(context_capture.c.owner_id == owner_id)
                        )
                    )
                    .mappings()
                    .all()
                )
            by_id = {row["id"]: row for row in rows}
            for step in (conversation_step, memory_step):
                row = by_id[step.id]
                assert row["deleted_at"] == now
                assert row["components_cipher"] == b""
                assert row["recalled_memory_ids"] == []
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_eviction_is_scoped_to_recording_owner(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_a = uuid4()
            owner_b = uuid4()
            await _insert_owner(sessions, owner_a)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            components = _components(
                uuid4(),
                [
                    (
                        "messages",
                        "conversation_history",
                        "O" * 100,
                        {"turn_id": "t", "message_index": 0},
                    )
                ],
            )
            payload_size = prepare_capture_payload(
                components, step_max_bytes=4096
            ).stored_bytes
            assert payload_size >= 64
            store = PostgresContextCapture(
                sessions,
                cipher,
                step_max_bytes=payload_size,
                total_max_bytes=payload_size * 2,
            )
            base = datetime(2026, 12, 27, 4, 30, tzinfo=UTC)
            b_first = _step(owner_b, started_at=base, components=components)
            b_second = _step(
                owner_b,
                started_at=base + timedelta(seconds=1),
                components=components,
            )
            # Seed captures for a second owner id; the product enforces a
            # single owner row, so bypass the owner foreign key while seeding.
            async with sessions() as session, session.begin():
                await session.execute(
                    text("ALTER TABLE context_capture DISABLE TRIGGER ALL")
                )
            try:
                await store.record(b_first)
                await store.record(b_second)
            finally:
                async with sessions() as session, session.begin():
                    await session.execute(
                        text("ALTER TABLE context_capture ENABLE TRIGGER ALL")
                    )

            a_first = _step(
                owner_a,
                started_at=base + timedelta(seconds=2),
                components=components,
            )
            await store.record(a_first)
            async with sessions() as session:
                owner_b_ids = (
                    (
                        await session.execute(
                            select(context_capture.c.id).where(
                                context_capture.c.owner_id == owner_b
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert set(owner_b_ids) == {b_first.id, b_second.id}

            a_second = _step(
                owner_a,
                started_at=base + timedelta(seconds=3),
                components=components,
            )
            a_third = _step(
                owner_a,
                started_at=base + timedelta(seconds=4),
                components=components,
            )
            await store.record(a_second)
            await store.record(a_third)
            async with sessions() as session:
                owner_a_ids = (
                    (
                        await session.execute(
                            select(context_capture.c.id).where(
                                context_capture.c.owner_id == owner_a
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                owner_b_ids = (
                    (
                        await session.execute(
                            select(context_capture.c.id).where(
                                context_capture.c.owner_id == owner_b
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert set(owner_a_ids) == {a_second.id, a_third.id}
            assert set(owner_b_ids) == {b_first.id, b_second.id}
            tombstones = await _capture_tombstones(
                sessions,
                [b_first.id, b_second.id, a_first.id, a_second.id, a_third.id],
            )
            assert set(tombstones) == {a_first.id}
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_export_fails_closed_when_audit_insert_fails(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            stream_id = uuid4()
            step = _step(
                owner_id,
                stream_id=stream_id,
                started_at=datetime(2026, 12, 26, 4, 0, tzinfo=UTC),
            )
            await store.record(step)

            async def fail_audit(
                self: PostgresContextCapture,
                session: Any,
                owner_id: UUID,
                kind: CaptureStreamKind,
                stream_id: UUID,
                *,
                redacted: bool,
                trace_id: UUID,
            ) -> None:
                del self, session, owner_id, kind, stream_id, redacted, trace_id
                raise SQLAlchemyError("synthetic audit failure")

            monkeypatch.setattr(PostgresContextCapture, "_audit_export", fail_audit)

            with pytest.raises(ContextCaptureUnavailable):
                await store.export(owner_id, "conversation", stream_id)

            async def authorize(_request: Request) -> UUID:
                return owner_id

            app = create_app(authorize=authorize, origin=ORIGIN)
            app.state.context_capture = store
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN
            ) as client:
                response = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export"
                )
                assert response.status_code == 503
                assert response.json()["code"] == "storage_unavailable"
                assert response.headers["cache-control"] == "no-store"

            async with sessions() as session:
                rows = (
                    (
                        await session.execute(
                            select(auth_audit).where(auth_audit.c.actor_id == owner_id)
                        )
                    )
                    .mappings()
                    .all()
                )
            assert not rows
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_export_audits_when_auth_disabled(postgres_dsn: str) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            stream_id = uuid4()
            step = _step(
                owner_id,
                stream_id=stream_id,
                started_at=datetime(2026, 12, 26, 5, 0, tzinfo=UTC),
            )
            await store.record(step)

            auth_store = MemoryNormalizedAuthStore()
            await auth_store.seed_owner(owner_id, now=datetime.now(UTC))
            app = create_app()
            install_auth(
                app,
                AuthSettings(origin="https://testserver", mode="disabled"),
                auth_store,
            )
            app.state.context_capture = store

            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transport, base_url="https://testserver"
            ) as client:
                response = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export"
                )
                assert response.status_code == 200, response.text
                assert response.headers["cache-control"] == "no-store"

            trace_id = UUID(response.headers["x-trace-id"])
            rows = await _audit_rows(sessions, trace_id)
            assert len(rows) == 1
            assert rows[0]["event"] == "diagnostics.context_exported"
            assert rows[0]["outcome"] == "ok"
            assert rows[0]["actor_id"] == owner_id
            assert rows[0]["target_id"] == (
                f"context_capture:conversation:{stream_id}:raw"
            )
            assert rows[0]["status_code"] == 200
            assert any(
                item.event == "disabled_access" for item in auth_store.audit_records
            )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["conversation", "agentic_task_run"])
@pytest.mark.parametrize("redacted", [False, True])
def test_export_audit_target_id_fits_for_all_stream_kinds(
    kind: CaptureStreamKind, redacted: bool
) -> None:
    stream_id = uuid4()
    mode = "redacted" if redacted else "raw"
    target_id = _export_target_id(kind, stream_id, redacted=redacted)
    assert len(target_id) <= 128
    assert target_id == f"context_capture:{kind}:{stream_id}:{mode}"
    assert target_id.endswith(f":{mode}")


def test_context_capture_store_validates_size_limits() -> None:
    cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
    with pytest.raises(ValueError):
        PostgresContextCapture(None, cipher, step_max_bytes=63)
    with pytest.raises(ValueError):
        PostgresContextCapture(None, cipher, step_max_bytes=1024, total_max_bytes=512)
    store = PostgresContextCapture(None, cipher, step_max_bytes=64, total_max_bytes=64)
    assert store is not None


def test_context_capture_truncates_oversized_step_and_exposes_flags(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(
                sessions,
                cipher,
                step_max_bytes=700,
                total_max_bytes=4096,
            )
            components = _components(
                uuid4(),
                [
                    (
                        "system",
                        "core_prompt",
                        "SMALL-CORE",
                        {"turn_id": "t", "message_index": 0},
                    ),
                    (
                        "messages",
                        "conversation_history",
                        "X" * 5_000,
                        {"turn_id": "t", "message_index": 1},
                    ),
                ],
            )
            step = _step(
                owner_id,
                started_at=datetime(2026, 12, 27, 1, 0, tzinfo=UTC),
                components=components,
            )
            await store.record(step)
            async with sessions() as session:
                row = (
                    (
                        await session.execute(
                            select(context_capture).where(
                                context_capture.c.id == step.id
                            )
                        )
                    )
                    .mappings()
                    .one()
                )
            assert row["capture_status"] == "captured"
            assert row["missing_reason"] is None
            assert row["truncated"] is True
            assert row["truncation_reason"] == "step_size_limit"
            assert 0 < row["stored_bytes"] <= 700
            assert row["components_cipher"] is not None
            assert row["key_version"] == 1

            view = await store.step(
                owner_id,
                "conversation",
                step.stream_id,
                step.id,
                include_bodies=True,
            )
            assert view.capture_status == "captured"
            assert view.missing_reason is None
            assert view.truncated is True
            assert view.truncation_reason == "step_size_limit"
            assert view.stored_bytes == row["stored_bytes"]
            assert len(view.components) == 2
            small, large = view.components
            assert small.body == "SMALL-CORE"
            assert small.truncated is False
            assert small.chars == components[0].chars
            assert small.tokens == components[0].tokens
            assert small.token_offset == components[0].token_offset
            assert large.truncated is True
            assert isinstance(large.body, str)
            original_large = components[1].body
            assert isinstance(original_large, str)
            assert large.body != original_large
            assert original_large.startswith(large.body)
            assert large.chars == components[1].chars
            assert large.tokens == components[1].tokens
            assert large.token_offset == components[1].token_offset

            redacted = await store.export(
                owner_id, "conversation", step.stream_id, redacted=True
            )
            assert redacted.redacted is True
            assert redacted.stream.character is not None
            assert redacted.stream.character.name is None
            redacted_step = redacted.steps[0]
            assert redacted_step.truncated is True
            assert redacted_step.truncation_reason == "step_size_limit"
            redacted_large = redacted_step.components[1]
            assert redacted_large.truncated is True
            stored_text = large.body
            assert isinstance(stored_text, str)
            body = redacted_large.body
            assert isinstance(body, dict)
            assert set(body) == {"length", "sha256"}
            length = body["length"]
            assert isinstance(length, int)
            assert length < redacted_large.chars
            assert length == len(stored_text)
            assert (
                body["sha256"]
                == hashlib.sha256(stored_text.encode("utf-8")).hexdigest()
            )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_missing_rows_round_trip_and_api_reason(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            base = datetime(2026, 12, 27, 2, 0, tzinfo=UTC)
            stream_id = uuid4()
            first = _step(
                owner_id,
                stream_id=stream_id,
                started_at=base,
            )
            second = _step(
                owner_id,
                stream_id=stream_id,
                started_at=base + timedelta(seconds=1),
            )
            await store.record_missing(first, reason="write_failed")
            await store.record_missing(second, reason="store_unavailable")
            await store.record_missing(first, reason="store_unavailable")

            async with sessions() as session:
                row = (
                    (
                        await session.execute(
                            select(context_capture).where(
                                context_capture.c.id == first.id
                            )
                        )
                    )
                    .mappings()
                    .one()
                )
            assert row["capture_status"] == "missing"
            assert row["missing_reason"] == "write_failed"
            assert row["components_cipher"] is None
            assert row["key_version"] is None
            assert row["truncated"] is False
            assert row["truncation_reason"] is None
            assert row["stored_bytes"] == 0

            detail = await store.step(owner_id, "conversation", stream_id, first.id)
            assert detail.capture_status == "missing"
            assert detail.missing_reason == "write_failed"
            assert detail.components == []
            assert detail.truncated is False
            assert detail.truncation_reason is None
            assert detail.stored_bytes == 0
            steps = await store.steps(
                owner_id, "conversation", stream_id, include_bodies=True
            )
            assert [
                (item.capture_status, item.missing_reason) for item in steps.steps
            ] == [
                ("missing", "write_failed"),
                ("missing", "store_unavailable"),
            ]
            assert all(item.components == [] for item in steps.steps)

            redacted = await store.export(
                owner_id, "conversation", stream_id, redacted=True
            )
            assert redacted.redacted is True
            assert redacted.stream.character is not None
            assert redacted.stream.character.name is None
            assert [
                (
                    item.capture_status,
                    item.missing_reason,
                    item.components,
                    item.settings.character_name,
                )
                for item in redacted.steps
            ] == [
                ("missing", "write_failed", [], None),
                ("missing", "store_unavailable", [], None),
            ]

            async def authorize(_request: Request) -> UUID:
                return owner_id

            app = create_app(authorize=authorize, origin=ORIGIN)
            app.state.context_capture = store
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
            ) as client:
                response = await client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/steps"
                )
                assert response.status_code == 200, response.text
                document = response.json()
                assert [
                    (step["capture_status"], step["missing_reason"])
                    for step in document["steps"]
                ] == [
                    ("missing", "write_failed"),
                    ("missing", "store_unavailable"),
                ]
                assert document["steps"][0]["components"] == []
                assert document["steps"][0]["truncated"] is False
                assert document["steps"][0]["stored_bytes"] == 0
                assert document["steps"][0]["missing_reason"] == "write_failed"
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_evicts_oldest_active_captured_rows_over_total_limit(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            components = _components(
                uuid4(),
                [
                    (
                        "messages",
                        "conversation_history",
                        "A" * 100,
                        {"turn_id": "t", "message_index": 0},
                    )
                ],
            )
            payload_size = prepare_capture_payload(
                components, step_max_bytes=4096
            ).stored_bytes
            assert payload_size >= 64
            store = PostgresContextCapture(
                sessions,
                cipher,
                step_max_bytes=payload_size,
                total_max_bytes=payload_size * 2,
            )
            base = datetime(2026, 12, 27, 3, 0, tzinfo=UTC)
            missing = _step(
                owner_id,
                started_at=base - timedelta(seconds=1),
                components=components,
            )
            await store.record_missing(missing, reason="store_unavailable")
            first = _step(owner_id, started_at=base, components=components)
            second = _step(
                owner_id,
                started_at=base + timedelta(seconds=1),
                components=components,
            )
            third = _step(
                owner_id,
                started_at=base + timedelta(seconds=2),
                components=components,
            )
            await store.record(first)
            await store.record(second)
            await store.record(third)
            async with sessions() as session:
                rows = (
                    await session.execute(
                        select(
                            context_capture.c.id,
                            context_capture.c.capture_status,
                            context_capture.c.stored_bytes,
                        ).where(context_capture.c.owner_id == owner_id)
                    )
                ).all()
            remaining = {row.id: row for row in rows}
            assert missing.id in remaining
            assert remaining[missing.id].capture_status == "missing"
            assert first.id not in remaining
            assert {second.id, third.id} <= set(remaining)
            total_captured = sum(
                row.stored_bytes for row in rows if row.capture_status == "captured"
            )
            assert total_captured <= payload_size * 2
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_capacity_eviction_writes_tombstones_for_evicted_rows_only(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            components = _components(
                uuid4(),
                [
                    (
                        "messages",
                        "conversation_history",
                        "E" * 100,
                        {"turn_id": "t", "message_index": 0},
                    )
                ],
            )
            payload_size = prepare_capture_payload(
                components, step_max_bytes=4096
            ).stored_bytes
            assert payload_size >= 64
            store = PostgresContextCapture(
                sessions,
                cipher,
                step_max_bytes=payload_size,
                total_max_bytes=payload_size,
            )
            base = datetime(2026, 12, 27, 3, 30, tzinfo=UTC)
            missing = _step(
                owner_id,
                started_at=base - timedelta(seconds=1),
                components=components,
            )
            await store.record_missing(missing, reason="store_unavailable")
            evicted_character = _step(
                owner_id,
                started_at=base,
                character_name="Aria",
                components=components,
            )
            evicted_shared = _step(
                owner_id,
                started_at=base + timedelta(seconds=1),
                character_name=None,
                bundle_version=None,
                components=components,
            )
            kept = _step(
                owner_id,
                started_at=base + timedelta(seconds=2),
                components=components,
            )
            await store.record(evicted_character)
            await store.record(evicted_shared)
            await store.record(kept)

            async with sessions() as session:
                rows = (
                    (
                        await session.execute(
                            select(context_capture.c.id).where(
                                context_capture.c.owner_id == owner_id
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert set(rows) == {missing.id, kept.id}

            tombstones = await _capture_tombstones(
                sessions,
                [
                    missing.id,
                    evicted_character.id,
                    evicted_shared.id,
                    kept.id,
                ],
            )
            assert set(tombstones) == {evicted_character.id, evicted_shared.id}
            assert tombstones[evicted_character.id]["scope_kind"] == "character"
            assert tombstones[evicted_shared.id]["scope_kind"] == "owner_shared"
            for step_id in (evicted_character.id, evicted_shared.id):
                assert tombstones[step_id]["propagation_state"] == "propagated"
                assert tombstones[step_id]["version"] == 1
                assert tombstones[step_id]["deleted_at"] is not None
            assert missing.id not in tombstones
            assert kept.id not in tombstones
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_concurrent_record_respects_total_limit(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=8, pool_timeout=5.0, command_timeout=5.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            components = _components(
                uuid4(),
                [
                    (
                        "messages",
                        "conversation_history",
                        "C" * 100,
                        {"turn_id": "t", "message_index": 0},
                    )
                ],
            )
            payload_size = prepare_capture_payload(
                components, step_max_bytes=4096
            ).stored_bytes
            assert payload_size >= 64
            total_max_bytes = payload_size * 2
            store = PostgresContextCapture(
                sessions,
                cipher,
                step_max_bytes=payload_size,
                total_max_bytes=total_max_bytes,
            )
            base = datetime(2026, 12, 27, 3, 30, tzinfo=UTC)
            steps = [
                _step(
                    owner_id,
                    started_at=base + timedelta(seconds=index),
                    components=components,
                )
                for index in range(4)
            ]
            await asyncio.gather(*(store.record(item) for item in steps))
            async with sessions() as session:
                rows = (
                    await session.execute(
                        select(
                            context_capture.c.id,
                            context_capture.c.capture_status,
                            context_capture.c.stored_bytes,
                        ).where(context_capture.c.owner_id == owner_id)
                    )
                ).all()
            remaining = {row.id: row for row in rows}
            assert steps[-1].id in remaining
            total_captured = sum(
                row.stored_bytes for row in rows if row.capture_status == "captured"
            )
            assert total_captured <= total_max_bytes
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_unavailable_reasons_are_classified(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            await _insert_owner(sessions, owner_id)
            cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
            store = PostgresContextCapture(sessions, cipher)
            step = _step(
                owner_id,
                started_at=datetime(2026, 12, 27, 4, 0, tzinfo=UTC),
            )
            await store.record(step)

            legacy_payload = json.dumps(
                {
                    "schema_version": 1,
                    "components": [
                        {
                            "location": "system",
                            "kind": "core_prompt",
                            "chars": 5,
                            "tokens": 2,
                            "token_measured": False,
                            "token_offset": 0,
                            "ref": None,
                            "body": "LEGACY",
                        }
                    ],
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            legacy_cipher, legacy_version = cipher.encrypt(
                legacy_payload, b"context-capture:" + step.id.bytes
            )
            async with sessions() as session, session.begin():
                await session.execute(
                    update(context_capture)
                    .where(context_capture.c.id == step.id)
                    .values(
                        components_cipher=legacy_cipher,
                        key_version=legacy_version,
                    )
                )
            legacy_view = await store.step(
                owner_id, "conversation", step.stream_id, step.id
            )
            assert legacy_view.components[0].body == "LEGACY"
            assert legacy_view.components[0].truncated is False
            assert legacy_view.truncated is False
            assert legacy_view.truncation_reason is None

            wrong_store = PostgresContextCapture(
                sessions, ChatCipher({1: token_bytes(32)}, active_version=1)
            )
            with pytest.raises(ContextCaptureUnavailable) as wrong_error:
                await wrong_store.step(
                    owner_id, "conversation", step.stream_id, step.id
                )
            assert wrong_error.value.reason == "encryption_unavailable"
            assert wrong_error.value.code == "encryption_unavailable"

            malformed_cipher, malformed_version = cipher.encrypt(
                "not json", b"context-capture:" + step.id.bytes
            )
            async with sessions() as session, session.begin():
                await session.execute(
                    update(context_capture)
                    .where(context_capture.c.id == step.id)
                    .values(
                        components_cipher=malformed_cipher,
                        key_version=malformed_version,
                    )
                )
            with pytest.raises(ContextCaptureUnavailable) as corrupt_error:
                await store.step(owner_id, "conversation", step.stream_id, step.id)
            assert corrupt_error.value.reason == "corrupt_payload"
            assert corrupt_error.value.code == "corrupt_payload"

            def broken_factory():
                raise OSError("synthetic-db-unavailable")

            broken_store = PostgresContextCapture(broken_factory, cipher)
            with pytest.raises(ContextCaptureUnavailable) as db_error:
                await broken_store.enabled(owner_id)
            assert db_error.value.reason == "database_unavailable"
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_api_reports_context_capture_unavailable_reason_without_store() -> None:
    async def exercise() -> None:
        owner_id = uuid4()

        async def authorize(_request: Request) -> UUID:
            return owner_id

        app = create_app(authorize=authorize, origin=ORIGIN)
        app.state.context_capture = None
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            response = await client.get("/api/v1/diagnostics/context/streams")
        assert response.status_code == 503
        assert response.json()["code"] == "storage_unavailable"
        assert response.json()["reason"] == "store_not_configured"

    asyncio.run(exercise())
