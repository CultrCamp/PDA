"""Widget part persistence, dual-device replay, cancellation and encryption (ADR-015)."""

from __future__ import annotations

import asyncio
import json
from base64 import b64encode
from collections.abc import AsyncGenerator
from pathlib import Path
from secrets import token_bytes
from uuid import UUID, uuid4

from sqlalchemy import select

from chat_fixture import seed
from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_mcp.manager import MCPManager
from pda_mcp.model import IntegrationCreate, IntegrationKind
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_mcp.widgets import WidgetEngine
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.parts import TextPart, WidgetPart, WidgetRecord
from pda_persistence.resources import open_chat
from pda_persistence.schema import message_part, widget_instance
from pda_persistence.settings import ChatSettings
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMEvent,
    LLMRequest,
    LLMToolCall,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_security.service import ToolService
from pda_security.tools import ToolRegistry
from pda_worker.chat import ChatWorker
from pda_worker.chat_tools import tool_alias
from test_chat_tool_loop import _ScriptedProvider


def _settings(tmp_path: Path, postgres_dsn: str, fake_redis_url: str) -> ChatSettings:
    owner_id = uuid4()
    key = b64encode(token_bytes(32)).decode()
    keys = tmp_path / "chat-keys.json"
    keys.write_text(f'{{"1":"{key}"}}', encoding="utf-8")
    postgres_ref = tmp_path / "postgres"
    postgres_ref.write_text(postgres_dsn, encoding="utf-8")
    redis_ref = tmp_path / "redis"
    redis_ref.write_text(fake_redis_url, encoding="utf-8")
    return ChatSettings(
        schema_version=1,
        owner_id=owner_id,
        postgres_ref=postgres_ref,
        redis_ref=redis_ref,
        chat_keys_ref=keys,
        active_key_version=1,
        gateway_slot_directory=tmp_path / "worker-slot",
    )


def _widget_record() -> WidgetRecord:
    return WidgetRecord(
        part=WidgetPart(
            widget_id="card",
            mode="template",
            html="<section><p>ok</p></section>",
            template_hash="a" * 64,
            widget_version=2,
        ),
        template="<section><p>{{ state }}</p></section>",
        data={"state": "ok"},
    )


def _generated_widget_record() -> WidgetRecord:
    return WidgetRecord(
        part=WidgetPart(
            widget_id=None,
            mode="generated",
            html="<p>inline</p>",
            template_hash="b" * 64,
            widget_version=1,
        ),
        template="<p>{{ note }}</p>",
        data={"note": "inline"},
    )


def test_widget_parts_persist_for_second_device_history_and_replay(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    settings = _settings(tmp_path, postgres_dsn, fake_redis_url)

    async def exercise() -> None:
        await seed(settings)
        widget = _widget_record()
        generated = _generated_widget_record()
        async with open_chat(settings) as (store, _wakeup):
            turn = await store.submit(
                settings.owner_id, uuid4(), "상태 알려줘", uuid4()
            )
            claim = await store.claim(settings.owner_id, uuid4())
            assert claim is not None and claim.turn.id == turn.id
            assert await store.delta(claim, "상태입니다")
            assert await store.voice(claim, "상태입니다")
            await store.finish(
                claim,
                "chat.completed",
                reply="상태입니다",
                parts=(TextPart(text="상태입니다"), widget, generated),
            )

        # A second device opens the same store and reads stored parts/events.
        async with open_chat(settings) as (other_device, _wakeup):
            messages = await other_device.messages(settings.owner_id, 0, 10)
            assistant = [m for m in messages if m.role == "assistant"]
            assert len(assistant) == 1
            assert assistant[0].text == "상태입니다"
            assert assistant[0].parts == (
                TextPart(text="상태입니다"),
                widget.part,
                generated.part,
            )
            for part in assistant[0].parts[1:]:
                assert isinstance(part, WidgetPart)
                assert "placement" not in part.model_dump(mode="json")
            events = await other_device.events(settings.owner_id, 0, 50)
            types = [event.type for event in events]
            assert types.count("chat.part") == 2
            assert types.index("chat.part") < types.index("chat.completed")
            part_events = [event for event in events if event.type == "chat.part"]
            assert [e.payload.part for e in part_events] == [
                widget.part,
                generated.part,
            ]
            for event in part_events:
                event_json = event.model_dump(mode="json")
                assert "placement" not in event_json["payload"]["part"]

        # Stored rows keep only ciphertext for rendered HTML, source and data.
        engine = create_engine(postgres_dsn)
        try:
            sessions = create_sessionmaker(engine)
            async with sessions() as session:
                part_rows = (
                    (await session.execute(select(message_part))).mappings().all()
                )
                widget_rows = (
                    (await session.execute(select(widget_instance))).mappings().all()
                )
        finally:
            await engine.dispose()
        assert {row["part_type"] for row in part_rows} == {"text", "widget"}
        assert len(widget_rows) == 2
        template_row = next(row for row in widget_rows if row["widget_id"] == "card")
        assert template_row["render_mode"] == "template"
        # The DB column keeps its server default until #297 drops it.
        assert template_row["placement"] == "inline"
        assert b"<p>ok</p>" not in template_row["sanitized_html_cipher"]
        assert b"{{ state }}" not in template_row["source_cipher"]
        assert b"state" not in template_row["data_cipher"]
        assert template_row["key_version"] == 1
        generated_row = next(row for row in widget_rows if row["widget_id"] is None)
        assert generated_row["render_mode"] == "generated"
        assert generated_row["placement"] == "inline"
        assert b"<p>inline</p>" not in generated_row["sanitized_html_cipher"]
        assert b"{{ note }}" not in generated_row["source_cipher"]

    asyncio.run(exercise())


def test_cancelled_turn_drops_widget_parts_and_part_events(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    settings = _settings(tmp_path, postgres_dsn, fake_redis_url)

    async def exercise() -> None:
        await seed(settings)
        async with open_chat(settings) as (store, _wakeup):
            turn = await store.submit(settings.owner_id, uuid4(), "상태", uuid4())
            claim = await store.claim(settings.owner_id, uuid4())
            assert claim is not None
            assert await store.delta(claim, "부분")
            cancelled = await store.cancel(settings.owner_id, turn.id)
            assert cancelled.state == "running"
            await store.finish(
                claim,
                "chat.completed",
                reply="부분 응답",
                parts=(TextPart(text="부분 응답"), _widget_record()),
            )
            events = await store.events(settings.owner_id, 0, 100)
            assert [e.type for e in events if e.stream_id == turn.id][-1] == (
                "chat.cancelled"
            )
            assert not any(
                e.type == "chat.part" and e.stream_id == turn.id for e in events
            )
            messages = await store.messages(settings.owner_id, 0, 10)
            assert not any(
                m.role == "assistant" and m.turn_id == turn.id for m in messages
            )

    asyncio.run(exercise())


def test_ephemeral_store_keeps_widget_parts_in_memory_only() -> None:
    from pda_persistence.chat import ActiveSnapshot
    from pda_persistence.ephemeral import EphemeralConversationStore

    async def exercise() -> None:
        store = EphemeralConversationStore()
        owner = uuid4()
        await store.start(
            owner,
            ActiveSnapshot(persona_id=uuid4(), persona_name="Main"),
        )
        turn = await store.submit(owner, uuid4(), "상태", uuid4())
        claim = await store.claim(owner, uuid4())
        assert claim is not None and claim.ephemeral
        assert await store.delta(claim, "상태")
        await store.finish(
            claim,
            "chat.completed",
            reply="상태",
            parts=(TextPart(text="상태"), _widget_record()),
        )
        messages = await store.messages(owner, 0, 10)
        assistant = next(m for m in messages if m.role == "assistant")
        assert assistant.parts == (TextPart(text="상태"), _widget_record().part)
        assert "placement" not in assistant.parts[1].model_dump(mode="json")
        events = await store.events(owner, 0, 50)
        types = [event.type for event in events if event.stream_id == turn.id]
        assert types.index("chat.part") < types.index("chat.completed")
        part_event = next(
            event
            for event in events
            if event.type == "chat.part" and event.stream_id == turn.id
        )
        assert "placement" not in part_event.model_dump(mode="json")["payload"]["part"]

    asyncio.run(exercise())


async def _widget_turn_manager(owner: UUID):
    integrations = InMemoryIntegrationStore()
    transport = MockMCPTransport(
        tools=[{"name": "status", "description": "Read status"}],
        widgets=[
            {
                "widget_id": "card",
                "mode": "template",
                "template": "<p>{{ state }}</p>",
                "version": 2,
            }
        ],
        results={"status": {"state": "<b>ok</b>"}},
    )
    manager = MCPManager(
        integrations,
        http_allowlist=frozenset({"mcp.example.test"}),
        transport_factory=lambda _, _secret: transport,
    )
    await manager.register(
        owner,
        IntegrationCreate(
            label="monitoring",
            kind=IntegrationKind.MCP_HTTP,
            endpoint="https://mcp.example.test/mcp",
            widget_enabled=True,
        ),
    )
    return manager, WidgetEngine(integrations)


def _widget_turn_scripts() -> list[dict[str, object]]:
    return [
        {
            "tool_calls": (
                LLMToolCall(
                    id="call-data",
                    name=tool_alias("monitoring.status"),
                    arguments='{"payload":{}}',
                ),
            )
        },
        {
            "tool_calls": (
                LLMToolCall(
                    id="call-widget",
                    name=tool_alias("widget.render"),
                    arguments=(
                        '{"mode":"template","widget_id":"card",'
                        '"data":{"state":"<b>ok</b>"}}'
                    ),
                ),
            )
        },
        {"deltas": ('{"version":1,"chat":"상태입니다.","voice":"상태입니다."}',)},
    ]


def test_tool_rendered_widget_persists_events_and_replays_on_second_device(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    settings = _settings(tmp_path, postgres_dsn, fake_redis_url)

    async def exercise() -> None:
        await seed(settings)
        owner = settings.owner_id
        manager, widget_engine = await _widget_turn_manager(owner)
        provider = _ScriptedProvider(_widget_turn_scripts())
        async with open_chat(settings) as (store, _wakeup):
            await store.submit(owner, uuid4(), "상태 알려줘", uuid4())
            gateway = LLMGateway(
                provider,
                slot_store=LLMSlotStore(
                    settings.gateway_slot_directory, subscription_id=owner
                ),
                timeout_seconds=2,
            )
            worker = ChatWorker(
                store,
                MainAgent(gateway, "mock-text"),
                owner,
                widget_engine=widget_engine,
                tool_service=ToolService(MemoryToolStore(), ToolRegistry()),
                mcp_manager=manager,
            )
            assert await worker.tick() is True

        async with open_chat(settings) as (other_device, _wakeup):
            messages = await other_device.messages(owner, 0, 10)
            assistant = [message for message in messages if message.role == "assistant"]
            assert len(assistant) == 1
            assert assistant[0].text == "상태입니다."
            assert isinstance(assistant[0].parts[0], TextPart)
            widget_part = assistant[0].parts[1]
            assert isinstance(widget_part, WidgetPart)
            assert widget_part.widget_id == "card"
            assert widget_part.mode == "template"
            assert not hasattr(widget_part, "placement")
            assert "placement" not in widget_part.model_dump(mode="json")
            assert widget_part.html == "<p>&lt;b&gt;ok&lt;/b&gt;</p>"
            assert widget_part.widget_version == 2
            events = await other_device.events(owner, 0, 100)
            part_events = [event for event in events if event.type == "chat.part"]
            assert len(part_events) == 1
            assert part_events[0].payload.part == widget_part
            assert (
                "placement"
                not in part_events[0].model_dump(mode="json")["payload"]["part"]
            )
            types = [event.type for event in events]
            assert types.index("chat.part") < types.index("chat.completed")

        engine = create_engine(postgres_dsn)
        try:
            sessions = create_sessionmaker(engine)
            async with sessions() as session:
                part_rows = (
                    (await session.execute(select(message_part))).mappings().all()
                )
                widget_rows = (
                    (await session.execute(select(widget_instance))).mappings().all()
                )
        finally:
            await engine.dispose()
        widget_part_row = next(row for row in part_rows if row["part_type"] == "widget")
        assert widget_part_row["source_spec_cipher"] is not None
        assert widget_part_row["data_cipher"] is not None
        assert widget_part_row["widget_version"] == 2
        assert b"<p>{{ state }}</p>" not in widget_part_row["source_spec_cipher"]
        source_text = store._decrypt_field(
            widget_part_row["source_spec_cipher"],
            widget_part_row["key_version"],
            widget_part_row["id"],
        )
        data_text = store._decrypt_field(
            widget_part_row["data_cipher"],
            widget_part_row["key_version"],
            widget_part_row["id"],
        )
        assert source_text is not None and "<p>{{ state }}</p>" in source_text
        assert data_text is not None
        assert json.loads(data_text) == {"state": "<b>ok</b>"}
        widget_row = next(row for row in widget_rows if row["widget_id"] == "card")
        assert widget_row["render_mode"] == "template"
        # The DB column keeps its server default until #297 drops it.
        assert widget_row["placement"] == "inline"
        assert widget_row["template_hash"]

    asyncio.run(exercise())


class _CancelBeforeFinalProvider:
    def __init__(
        self,
        *,
        store,
        owner: UUID,
        turn_id: UUID,
        data_alias: str,
        widget_alias: str,
    ) -> None:
        self._store = store
        self._owner = owner
        self._turn_id = turn_id
        self._data_alias = data_alias
        self._widget_alias = widget_alias
        self.requests: list[LLMRequest] = []

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({"mock-text"}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.requests.append(request)
        if len(self.requests) == 1:
            inner = MockLLMProvider(
                model="mock-text",
                deltas=(),
                tool_calls=(
                    LLMToolCall(
                        id="call-data",
                        name=self._data_alias,
                        arguments='{"payload":{}}',
                    ),
                ),
            )
        elif len(self.requests) == 2:
            inner = MockLLMProvider(
                model="mock-text",
                deltas=(),
                tool_calls=(
                    LLMToolCall(
                        id="call-widget",
                        name=self._widget_alias,
                        arguments=(
                            '{"mode":"template","widget_id":"card",'
                            '"data":{"state":"<b>ok</b>"}}'
                        ),
                    ),
                ),
            )
        else:
            await self._store.cancel(self._owner, self._turn_id)
            inner = MockLLMProvider(model="mock-text", deltas=("취소될 답변",))
        async for event in inner.stream(request):
            yield event

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


def test_cancelled_tool_widget_generation_emits_no_part_or_message(
    tmp_path: Path, postgres_dsn: str, fake_redis_url: str
) -> None:
    settings = _settings(tmp_path, postgres_dsn, fake_redis_url)

    async def exercise() -> None:
        await seed(settings)
        owner = settings.owner_id
        manager, widget_engine = await _widget_turn_manager(owner)
        tool_store = MemoryToolStore()
        async with open_chat(settings) as (store, _wakeup):
            turn = await store.submit(owner, uuid4(), "상태 알려줘", uuid4())
            provider = _CancelBeforeFinalProvider(
                store=store,
                owner=owner,
                turn_id=turn.id,
                data_alias=tool_alias("monitoring.status"),
                widget_alias=tool_alias("widget.render"),
            )
            gateway = LLMGateway(
                provider,
                slot_store=LLMSlotStore(
                    settings.gateway_slot_directory, subscription_id=owner
                ),
                timeout_seconds=2,
            )
            worker = ChatWorker(
                store,
                MainAgent(gateway, "mock-text"),
                owner,
                widget_engine=widget_engine,
                tool_service=ToolService(tool_store, ToolRegistry()),
                mcp_manager=manager,
            )
            assert await worker.tick() is True

            messages = await store.messages(owner, 0, 10)
            assert not any(message.role == "assistant" for message in messages)
            events = await store.events(owner, 0, 100)
            turn_events = [event for event in events if event.stream_id == turn.id]
            assert [event.type for event in turn_events] == [
                "chat.queued",
                "chat.started",
                "chat.cancelled",
            ]
            assert not any(event.type == "chat.part" for event in turn_events)
        widget_audits = [
            audit for audit in tool_store.audit if audit.tool_id == "widget.render"
        ]
        assert [audit.event for audit in widget_audits] == [
            "proposed",
            "claimed",
            "succeeded",
        ]

    asyncio.run(exercise())
