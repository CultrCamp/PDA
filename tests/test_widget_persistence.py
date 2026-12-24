"""Widget part persistence, dual-device replay, cancellation and encryption (ADR-015)."""

from __future__ import annotations

import asyncio
from base64 import b64encode
from pathlib import Path
from secrets import token_bytes
from uuid import uuid4

from sqlalchemy import select

from chat_fixture import seed
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.parts import TextPart, WidgetPart, WidgetRecord
from pda_persistence.resources import open_chat
from pda_persistence.schema import message_part, widget_instance
from pda_persistence.settings import ChatSettings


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
            placement="screen",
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
            placement="inline",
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
            events = await other_device.events(settings.owner_id, 0, 50)
            types = [event.type for event in events]
            assert types.count("chat.part") == 2
            assert types.index("chat.part") < types.index("chat.completed")
            part_events = [event for event in events if event.type == "chat.part"]
            assert [e.payload.part for e in part_events] == [
                widget.part,
                generated.part,
            ]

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
        assert template_row["placement"] == "screen"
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
        events = await store.events(owner, 0, 50)
        types = [event.type for event in events if event.stream_id == turn.id]
        assert types.index("chat.part") < types.index("chat.completed")

    asyncio.run(exercise())
