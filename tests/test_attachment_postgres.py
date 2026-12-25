"""PostgreSQL attachment persistence, expiry cleanup and deletion tests (FR-17, #33)."""

import asyncio
import struct
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError

from pda_attachments import parse_attachment
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.chat import AttachmentGone, ChatConflict, ChatMissing
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.postgres import PostgresChat
from pda_persistence.routing import RoutingChat
from pda_persistence.schema import (
    attachment_blob,
    conversation,
    message,
    message_attachment,
    owner,
    persona,
    persona_traits,
)
from pda_persistence.settings import ChatCipher


def png_bytes(width: int = 2, height: int = 2) -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    return signature + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


async def _seed(dsn: str):
    assert await apply_migrations(dsn, Path("migrations")) != []
    owner_id, persona_id, conversation_id = uuid4(), uuid4(), uuid4()
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    async with sessions() as session, session.begin():
        await session.execute(insert(owner).values(id=owner_id))
        await session.execute(
            insert(persona).values(
                id=persona_id, owner_id=owner_id, name="Main", core_version=1
            )
        )
        await session.execute(
            insert(persona_traits).values(persona_id=persona_id, tone="concise")
        )
        await session.execute(
            insert(conversation).values(
                id=conversation_id, owner_id=owner_id, persona_id=persona_id
            )
        )
    return engine, sessions, cipher, owner_id, conversation_id


def test_postgres_attachment_upload_attach_load_and_scope(postgres_dsn: str) -> None:
    asyncio.run(exercise_upload_attach(postgres_dsn))


async def exercise_upload_attach(dsn: str) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    chat = PostgresChat(sessions, cipher)
    text_data = b"hello encrypted attachment"
    parsed_text = parse_attachment(text_data, "notes.txt", "text/plain")
    image_data = png_bytes()
    parsed_image = parse_attachment(image_data, "pic.png", "image/png")
    try:
        # Consent is mandatory at both the store and schema layers.
        with pytest.raises(ValueError):
            await chat.create_attachment(
                owner_id,
                conversation_id,
                parsed_text,
                text_data,
                consent=False,
                persistence=True,
            )
        async with sessions() as session, session.begin():
            ref = uuid4()
            await session.execute(
                insert(attachment_blob).values(
                    ref=ref,
                    owner_id=owner_id,
                    content_cipher=b"synthetic-ciphertext",
                    key_version=1,
                )
            )
            with pytest.raises(IntegrityError):
                async with session.begin_nested():
                    await session.execute(
                        insert(message_attachment).values(
                            id=uuid4(),
                            owner_id=owner_id,
                            conversation_id=conversation_id,
                            ref=ref,
                            kind="text",
                            mime="text/plain",
                            size=1,
                            content_hash="0" * 64,
                            consent=False,
                        )
                    )
            await session.execute(
                attachment_blob.delete().where(attachment_blob.c.ref == ref)
            )

        text_view = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed_text,
            text_data,
            consent=True,
            persistence=True,
        )
        image_view = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed_image,
            image_data,
            consent=True,
            persistence=True,
        )
        assert text_view.status == "uploaded"
        assert text_view.filename == "notes.txt"
        assert text_view.has_derived is True
        assert text_view.expires_at is not None
        assert image_view.has_derived is False

        # Original bytes and derived text are encrypted at rest.
        async with sessions() as session:
            row = (
                (
                    await session.execute(
                        select(message_attachment).where(
                            message_attachment.c.id == text_view.id
                        )
                    )
                )
                .mappings()
                .first()
            )
            blob = (
                (
                    await session.execute(
                        select(attachment_blob).where(
                            attachment_blob.c.ref == row["ref"]
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert row["filename_cipher"] != b"notes.txt"
            assert b"hello encrypted attachment" not in blob["content_cipher"]
            assert b"hello encrypted" not in row["derived_cipher"]

        content, view = await chat.attachment_content(owner_id, text_view.id)
        assert content == text_data
        assert view.id == text_view.id
        listed = await chat.list_attachments(owner_id, conversation_id)
        assert {item.id for item in listed} == {text_view.id, image_view.id}

        # Another owner cannot read or delete the attachment.
        other_owner = uuid4()
        with pytest.raises(ChatMissing):
            await chat.get_attachment(other_owner, text_view.id)
        with pytest.raises(ChatMissing):
            await chat.attachment_content(other_owner, text_view.id)

        key = uuid4()
        turn = await chat.submit(
            owner_id,
            key,
            "analyze the files",
            uuid4(),
            attachment_ids=(text_view.id, image_view.id),
        )
        messages = await chat.messages(owner_id, 0, 10)
        user_message = next(item for item in messages if item.role == "user")
        assert user_message.attachments
        assert {item.id for item in user_message.attachments} == {
            text_view.id,
            image_view.id,
        }
        assert all(
            item.status == "attached" and item.message_id == user_message.id
            for item in user_message.attachments
        )
        assert all(item.expires_at is not None for item in user_message.attachments)

        # Idempotent replay accepts the same text and attachment set, and
        # rejects a different set or reuse of an already attached attachment.
        replay = await chat.submit(
            owner_id,
            key,
            "analyze the files",
            uuid4(),
            attachment_ids=(text_view.id, image_view.id),
        )
        assert replay.id == turn.id
        with pytest.raises(ChatConflict):
            await chat.submit(
                owner_id,
                key,
                "analyze the files",
                uuid4(),
                attachment_ids=(text_view.id,),
            )
        with pytest.raises(ChatConflict):
            await chat.submit(
                owner_id,
                uuid4(),
                "reuse",
                uuid4(),
                attachment_ids=(text_view.id,),
            )

        claim = await chat.claim(owner_id, uuid4())
        assert claim is not None
        loaded = await chat.attachments_for_turn(claim)
        assert {item.id for item in loaded} == {text_view.id, image_view.id}
        text_loaded = next(item for item in loaded if item.id == text_view.id)
        image_loaded = next(item for item in loaded if item.id == image_view.id)
        assert text_loaded.derived_text == "hello encrypted attachment"
        assert text_loaded.image_bytes is None
        assert text_loaded.filename == "notes.txt"
        assert image_loaded.image_bytes == image_data
        assert image_loaded.derived_text is None
        await chat.finish(claim, "chat.completed", reply="done")

        # Retention change recalculates attachment expiry with the message.
        now = datetime.now(UTC)
        assert await chat.recalculate_expiry(owner_id, 7, now) >= 1
        stored = await chat.get_attachment(owner_id, text_view.id)
        assert stored.expires_at is not None
        async with sessions() as session:
            msg_expiry = await session.scalar(
                select(message.c.expires_at).where(message.c.id == user_message.id)
            )
        assert abs((stored.expires_at - msg_expiry) - timedelta(0)) < timedelta(
            seconds=5
        )
    finally:
        await engine.dispose()


def test_postgres_attachment_cleanup_delete_and_conversation_delete(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise_cleanup(postgres_dsn))


async def exercise_cleanup(dsn: str) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    chat = PostgresChat(sessions, cipher)
    now = datetime.now(UTC)
    try:
        data = b"expiring document"
        parsed = parse_attachment(data, "expire.txt", "text/plain")
        view = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        turn = await chat.submit(
            owner_id, uuid4(), "read it", uuid4(), attachment_ids=(view.id,)
        )
        claim = await chat.claim(owner_id, uuid4())
        assert claim is not None
        await chat.finish(claim, "chat.completed", reply="read")
        # Move the message expiry into the past, then run TTL cleanup.
        async with sessions() as session, session.begin():
            await session.execute(
                update(message)
                .where(message.c.turn_id == turn.id, message.c.role == "user")
                .values(expires_at=now - timedelta(minutes=1))
            )
        result = await chat.cleanup_expired(owner_id, now)
        assert result.messages_expired >= 1
        assert result.attachments_expired >= 1

        expired = await chat.get_attachment(owner_id, view.id)
        assert expired.status == "expired"
        assert expired.expired is True
        assert expired.has_derived is False
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, view.id)
        async with sessions() as session:
            blob_count = await session.scalar(
                select(func.count())
                .select_from(attachment_blob)
                .where(attachment_blob.c.owner_id == owner_id)
            )
            row = (
                (
                    await session.execute(
                        select(message_attachment).where(
                            message_attachment.c.id == view.id
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert blob_count == 0
            assert row["derived_cipher"] is None
            assert row["derived_key_version"] is None
            assert row["deleted_at"] is not None
        # The expired attachment is no longer offered to the model context.
        assert await chat.attachments_for_turn(claim) == []

        # Stale, never-attached uploads expire through the same cleanup.
        stale = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
            now=now - timedelta(hours=2),
        )
        result = await chat.cleanup_expired(owner_id, now)
        assert result.attachments_expired >= 1
        assert (await chat.get_attachment(owner_id, stale.id)).status == "expired"
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, stale.id)

        # Manual deletion clears the original and derived text immediately.
        fresh = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        deleted = await chat.delete_attachment(owner_id, fresh.id, now)
        assert deleted.status == "deleted"
        assert deleted.has_derived is False
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, fresh.id)
        again = await chat.delete_attachment(owner_id, fresh.id, now)
        assert again.status == "deleted"

        # Deleting the conversation removes every attachment row and blob.
        remaining = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        await chat.delete_conversation(owner_id, conversation_id, now)
        async with sessions() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(message_attachment)
                    .where(message_attachment.c.owner_id == owner_id)
                )
                == 0
            )
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(attachment_blob)
                    .where(attachment_blob.c.owner_id == owner_id)
                )
                == 0
            )
        with pytest.raises(ChatMissing):
            await chat.get_attachment(owner_id, remaining.id)
    finally:
        await engine.dispose()


def test_nonpersistent_attachment_is_cleared_after_turn_finish(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise_nonpersistent(postgres_dsn))


async def exercise_nonpersistent(dsn: str) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    chat = PostgresChat(sessions, cipher)
    try:
        data = b"transient document"
        parsed = parse_attachment(data, "temp.txt", "text/plain")
        transient = await chat.create_attachment(
            owner_id, conversation_id, parsed, data, consent=True, persistence=False
        )
        kept = await chat.create_attachment(
            owner_id, conversation_id, parsed, data, consent=True, persistence=True
        )
        await chat.submit(
            owner_id,
            uuid4(),
            "read both",
            uuid4(),
            attachment_ids=(transient.id, kept.id),
        )
        claim = await chat.claim(owner_id, uuid4())
        assert claim is not None
        # Both originals are available while the turn is running.
        assert len(await chat.attachments_for_turn(claim)) == 2
        await chat.finish(claim, "chat.completed", reply="done")
        cleared = await chat.get_attachment(owner_id, transient.id)
        assert cleared.status == "expired"
        assert cleared.expired is True
        assert cleared.has_derived is False
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, transient.id)
        remaining = await chat.get_attachment(owner_id, kept.id)
        assert remaining.status == "attached"
        assert (await chat.attachment_content(owner_id, kept.id))[0] == data
    finally:
        await engine.dispose()


def test_routing_chat_reads_durable_attachments_during_temporary_mode(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise_routing(postgres_dsn))


async def exercise_routing(dsn: str) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    ephemeral = EphemeralConversationStore()
    routing = RoutingChat(sessions, cipher, ephemeral)
    try:
        parsed = parse_attachment(b"durable data", "durable.txt", "text/plain")
        durable = await routing.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            b"durable data",
            consent=True,
            persistence=True,
        )
        await routing.ephemeral_start(owner_id)
        temporary_conversation = await routing.active(owner_id)
        assert temporary_conversation.ephemeral is True
        temporary = await routing.create_attachment(
            owner_id,
            temporary_conversation.id,
            parsed,
            b"temporary data",
            consent=True,
            persistence=True,
        )
        assert temporary.persistence is False
        # Durable attachments stay readable from history while temporary mode is on.
        assert (await routing.get_attachment(owner_id, durable.id)).id == durable.id
        assert (await routing.attachment_content(owner_id, durable.id))[0] == (
            b"durable data"
        )
        assert [
            item.id
            for item in await routing.list_attachments(owner_id, conversation_id)
        ] == [durable.id]
        # Temporary attachments remain in memory only.
        assert (await routing.attachment_content(owner_id, temporary.id))[0] == (
            b"temporary data"
        )
        assert [
            item.id
            for item in await routing.list_attachments(
                owner_id, temporary_conversation.id
            )
        ] == [temporary.id]
        await routing.ephemeral_stop(owner_id)
        with pytest.raises(ChatMissing):
            await routing.get_attachment(owner_id, temporary.id)
        assert (await routing.get_attachment(owner_id, durable.id)).id == durable.id
    finally:
        await engine.dispose()
