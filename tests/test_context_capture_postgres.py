"""PostgreSQL storage and HTTP API seam for context capture (issue #195)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from secrets import token_bytes
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import Request
from sqlalchemy import func, insert, select, update

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.main import create_app
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.context_capture import (
    CaptureConfigView,
    CaptureRetentionConfig,
    ContextCaptureConflict,
    ContextCaptureInvalid,
    ContextCaptureMissing,
    ContextCaptureUnavailable,
    PostgresContextCapture,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.postgres import PostgresChat
from pda_persistence.schema import (
    auth_audit,
    character_bundle,
    context_capture,
    owner,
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
    stream_id: UUID | None = None,
    turn_id: UUID | None = None,
    request_id: UUID | None = None,
    started_at: datetime,
    outcome: CaptureOutcome = "succeeded",
    error_code: str | None = None,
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
        stream_kind="conversation",
        stream_id=stream_id,
        turn_id=turn_id,
        trace_id=uuid4(),
        request_id=request_id or uuid4(),
        model="synthetic-model",
        provider_id=uuid4(),
        provider_key="synthetic-provider",
        core_prompt_version=1,
        prompt_hash="b" * 64,
        character_id=uuid4() if character_name else None,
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


def test_api_lists_streams_steps_and_exports_raw_json(postgres_dsn: str) -> None:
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
                other_export = await other_client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/export"
                )
                assert other_export.status_code == 404
                assert other_export.json()["code"] == "not_found"

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=unauthenticated),
                base_url=ORIGIN,
            ) as anonymous:
                assert (
                    await anonymous.get("/api/v1/diagnostics/context/streams")
                ).status_code == 401
                assert (
                    await anonymous.get(
                        f"/api/v1/diagnostics/context/streams/conversation/{stream_a}/export"
                    )
                ).status_code == 401

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=unavailable_app),
                base_url=ORIGIN,
            ) as unavailable:
                response = await unavailable.get("/api/v1/diagnostics/context/streams")
                assert response.status_code == 503
                assert response.json()["code"] == "storage_unavailable"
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

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=other_app), base_url=ORIGIN
            ) as other_client:
                other_export = await other_client.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export?redacted=true"
                )
                assert other_export.status_code == 404
                assert other_export.json()["code"] == "not_found"

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=unauthenticated),
                base_url=ORIGIN,
            ) as anonymous:
                anonymous_export = await anonymous.get(
                    f"/api/v1/diagnostics/context/streams/conversation/"
                    f"{stream_id}/export?redacted=true"
                )
                assert anonymous_export.status_code == 401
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
