"""PostgreSQL storage and HTTP API seam for context capture (issue #195)."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from secrets import token_bytes
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import Request
from sqlalchemy import insert, select, update

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.main import create_app
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.context_capture import (
    ContextCaptureUnavailable,
    PostgresContextCapture,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.postgres import PostgresChat
from pda_persistence.schema import (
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
