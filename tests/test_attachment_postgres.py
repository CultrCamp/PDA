"""PostgreSQL attachment persistence, expiry cleanup and deletion tests (FR-17, #33)."""

import asyncio
import struct
import zlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError

from pda_attachments import parse_attachment
from pda_file_storage import (
    FileObjectMeta,
    FileStorageError,
    FileStorageErrorCode,
    SystemFileIOProvider,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.attachments import attachment_storage_key, blob_binding
from pda_persistence.chat import (
    AttachmentGone,
    AttachmentStorageUnavailable,
    ChatConflict,
    ChatMissing,
    ChatUnavailable,
)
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


class _ProviderSpy:
    """SystemFileIOProvider wrapper that records calls and injects failures."""

    def __init__(
        self,
        inner: SystemFileIOProvider,
        *,
        read_error: FileStorageErrorCode | None = None,
        write_error: FileStorageErrorCode | None = None,
        cancel_write: bool = False,
        write_before_failure: bool = False,
    ) -> None:
        self._inner = inner
        self._read_error = read_error
        self._write_error = write_error
        self._cancel_write = cancel_write
        self._write_before_failure = write_before_failure
        self.calls: list[tuple[str, str]] = []

    @property
    def adapter_type(self) -> str:
        return self._inner.adapter_type

    @property
    def fingerprint(self) -> str:
        return self._inner.fingerprint

    async def write(self, key: str, data: bytes) -> None:
        self.calls.append(("write", key))
        if self._write_error is None and not self._cancel_write:
            await self._inner.write(key, data)
            return
        if self._write_before_failure:
            await self._inner.write(key, data)
        if self._cancel_write:
            raise asyncio.CancelledError
        assert self._write_error is not None
        raise FileStorageError(self._write_error)

    async def write_stream(
        self, key: str, chunks: AsyncIterator[bytes]
    ) -> None:
        self.calls.append(("write_stream", key))
        await self._inner.write_stream(key, chunks)

    def read_stream(self, key: str) -> AsyncIterator[bytes]:
        self.calls.append(("read_stream", key))
        return self._inner.read_stream(key)

    async def read_bytes(self, key: str, *, max_bytes: int) -> bytes:
        self.calls.append(("read_bytes", key))
        if self._read_error is not None:
            raise FileStorageError(self._read_error)
        return await self._inner.read_bytes(key, max_bytes=max_bytes)

    async def delete(self, key: str) -> None:
        self.calls.append(("delete", key))
        await self._inner.delete(key)

    async def stat(self, key: str) -> FileObjectMeta:
        self.calls.append(("stat", key))
        return await self._inner.stat(key)

    async def probe(self) -> None:
        self.calls.append(("probe", ""))
        await self._inner.probe()

    async def aclose(self) -> None:
        self.calls.append(("aclose", ""))
        await self._inner.aclose()


def _provider(tmp_path: Path) -> SystemFileIOProvider:
    return SystemFileIOProvider(str(tmp_path / "files"))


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


def test_postgres_attachment_upload_attach_load_and_scope(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(exercise_upload_attach(postgres_dsn, tmp_path))


async def exercise_upload_attach(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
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
            assert b"hello encrypted" not in row["derived_cipher"]
            assert blob["content_cipher"] is None
            assert blob["storage_adapter"] == "system_file_io"
            assert blob["storage_fingerprint"] == provider.fingerprint
            assert blob["storage_state"] == "stored"
            assert blob["storage_key"] == attachment_storage_key(
                owner_id, row["ref"]
            )
            assert blob["storage_key"] == f"attachments/{owner_id}/{row['ref']}"

        disk_path = (
            tmp_path / "files" / "attachments" / str(owner_id) / str(row["ref"])
        )
        raw = disk_path.read_bytes()
        assert b"hello encrypted attachment" not in raw
        decrypted = cipher.decrypt_bytes(
            raw, blob["key_version"], blob_binding(row["ref"])
        )
        assert decrypted == text_data
        assert await provider.read_bytes(blob["storage_key"], max_bytes=4096) == raw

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
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(exercise_cleanup(postgres_dsn, tmp_path))


async def exercise_cleanup(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    chat = PostgresChat(sessions, cipher, file_storage=_provider(tmp_path))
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
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(exercise_nonpersistent(postgres_dsn, tmp_path))


async def exercise_nonpersistent(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    chat = PostgresChat(sessions, cipher, file_storage=_provider(tmp_path))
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
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(exercise_routing(postgres_dsn, tmp_path))


async def exercise_routing(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    ephemeral = EphemeralConversationStore()
    routing = RoutingChat(
        sessions, cipher, ephemeral, file_storage=_provider(tmp_path)
    )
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


async def _seed_uploaded_attachment(
    sessions,
    chat: PostgresChat,
    owner_id: UUID,
    conversation_id: UUID,
    data: bytes,
) -> tuple[UUID, UUID, str]:
    parsed = parse_attachment(data, "original.txt", "text/plain")
    view = await chat.create_attachment(
        owner_id,
        conversation_id,
        parsed,
        data,
        consent=True,
        persistence=True,
    )
    async with sessions() as session:
        ref = (
            await session.execute(
                select(message_attachment.c.ref).where(
                    message_attachment.c.id == view.id
                )
            )
        ).scalar_one()
    return view.id, ref, attachment_storage_key(owner_id, ref)


def test_legacy_db_only_attachment_reads_without_file_storage(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_legacy_db_only(postgres_dsn))


async def _exercise_legacy_db_only(dsn: str) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    chat = PostgresChat(sessions, cipher)
    attachment_id, ref = uuid4(), uuid4()
    data = b"legacy database original"
    ciphertext, key_version = cipher.encrypt_bytes(data, blob_binding(ref))
    try:
        async with sessions() as session, session.begin():
            await session.execute(
                insert(attachment_blob).values(
                    ref=ref,
                    owner_id=owner_id,
                    content_cipher=ciphertext,
                    key_version=key_version,
                )
            )
            await session.execute(
                insert(message_attachment).values(
                    id=attachment_id,
                    owner_id=owner_id,
                    conversation_id=conversation_id,
                    message_id=None,
                    ref=ref,
                    kind="text",
                    mime="text/plain",
                    size=len(data),
                    content_hash="0" * 64,
                    consent=True,
                    persistence=True,
                    status="uploaded",
                )
            )
        content, view = await chat.attachment_content(owner_id, attachment_id)
        assert content == data
        assert view.id == attachment_id
    finally:
        await engine.dispose()


@pytest.mark.parametrize("code", ["unavailable", "not_found"])
def test_backfill_compat_attachment_falls_back_to_db_cipher(
    postgres_dsn: str,
    tmp_path: Path,
    code: FileStorageErrorCode,
) -> None:
    asyncio.run(_exercise_backfill_fallback(postgres_dsn, tmp_path, code))


async def _exercise_backfill_fallback(
    dsn: str, tmp_path: Path, code: FileStorageErrorCode
) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"backfill compatible original"
    try:
        attachment_id, ref, key = await _seed_uploaded_attachment(
            sessions, chat, owner_id, conversation_id, data
        )
        ciphertext = await provider.read_bytes(key, max_bytes=4096)
        async with sessions() as session, session.begin():
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == ref)
                .values(content_cipher=ciphertext)
            )
        failing = _ProviderSpy(provider, read_error=code)
        reader = PostgresChat(sessions, cipher, file_storage=failing)
        content, view = await reader.attachment_content(owner_id, attachment_id)
        assert content == data
        assert view.id == attachment_id
        assert failing.calls == [("read_bytes", key)]
    finally:
        await engine.dispose()


def test_storage_identity_mismatch_never_falls_back_to_db_cipher(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_identity_mismatch(postgres_dsn, tmp_path))


async def _exercise_identity_mismatch(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"identity mismatch original"
    try:
        attachment_id, ref, key = await _seed_uploaded_attachment(
            sessions, chat, owner_id, conversation_id, data
        )
        ciphertext = await provider.read_bytes(key, max_bytes=4096)
        async with sessions() as session, session.begin():
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == ref)
                .values(
                    content_cipher=ciphertext,
                    storage_adapter="s3_compatible",
                )
            )
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, attachment_id)

        async with sessions() as session, session.begin():
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == ref)
                .values(
                    storage_adapter=provider.adapter_type,
                    storage_fingerprint="system_file_io:mismatch",
                )
            )
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, attachment_id)

        async with sessions() as session, session.begin():
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == ref)
                .values(storage_fingerprint=provider.fingerprint)
            )
        assert (await chat.attachment_content(owner_id, attachment_id))[0] == data
    finally:
        await engine.dispose()


def test_missing_provider_object_without_db_cipher_is_gone(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_missing_object(postgres_dsn, tmp_path))


async def _exercise_missing_object(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"missing provider object"
    try:
        attachment_id, _ref, key = await _seed_uploaded_attachment(
            sessions, chat, owner_id, conversation_id, data
        )
        await provider.delete(key)
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, attachment_id)
    finally:
        await engine.dispose()


def test_provider_unavailable_without_db_cipher_is_storage_unavailable(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_provider_unavailable(postgres_dsn, tmp_path))


async def _exercise_provider_unavailable(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"unavailable provider object"
    try:
        attachment_id, _ref, key = await _seed_uploaded_attachment(
            sessions, chat, owner_id, conversation_id, data
        )
        failing = _ProviderSpy(provider, read_error="unavailable")
        reader = PostgresChat(sessions, cipher, file_storage=failing)
        with pytest.raises(AttachmentStorageUnavailable):
            await reader.attachment_content(owner_id, attachment_id)
        assert failing.calls == [("read_bytes", key)]
    finally:
        await engine.dispose()


@pytest.mark.parametrize("state", ["pending", "pending_delete"])
def test_non_stored_attachment_states_are_gone(
    postgres_dsn: str, tmp_path: Path, state: str
) -> None:
    asyncio.run(_exercise_non_stored_state(postgres_dsn, tmp_path, state))


async def _exercise_non_stored_state(dsn: str, tmp_path: Path, state: str) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"non stored attachment"
    try:
        attachment_id, ref, _key = await _seed_uploaded_attachment(
            sessions, chat, owner_id, conversation_id, data
        )
        async with sessions() as session, session.begin():
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == ref)
                .values(storage_state=state)
            )
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, attachment_id)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("cancel", [False, True])
def test_upload_write_failure_cleans_up_rows_and_provider_object(
    postgres_dsn: str, tmp_path: Path, cancel: bool
) -> None:
    asyncio.run(_exercise_write_failure(postgres_dsn, tmp_path, cancel))


async def _exercise_write_failure(
    dsn: str, tmp_path: Path, cancel: bool
) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    real = _provider(tmp_path)
    failing = _ProviderSpy(
        real,
        write_error=None if cancel else "unavailable",
        cancel_write=cancel,
        write_before_failure=True,
    )
    chat = PostgresChat(sessions, cipher, file_storage=failing)
    data = b"write failure original"
    parsed = parse_attachment(data, "fail.txt", "text/plain")
    try:

        async def attempt() -> None:
            await chat.create_attachment(
                owner_id,
                conversation_id,
                parsed,
                data,
                consent=True,
                persistence=True,
            )

        expected = asyncio.CancelledError if cancel else AttachmentStorageUnavailable
        with pytest.raises(expected):
            await attempt()

        write_keys = [key for op, key in failing.calls if op == "write"]
        assert len(write_keys) == 1
        key = write_keys[0]
        assert key.startswith(f"attachments/{owner_id}/")
        assert ("delete", key) in failing.calls
        with pytest.raises(FileStorageError) as missing:
            await real.read_bytes(key, max_bytes=4096)
        assert missing.value.code == "not_found"

        async with sessions() as session:
            attachment_rows = await session.scalar(
                select(func.count())
                .select_from(message_attachment)
                .where(message_attachment.c.owner_id == owner_id)
            )
            blob_rows = await session.scalar(
                select(func.count())
                .select_from(attachment_blob)
                .where(attachment_blob.c.owner_id == owner_id)
            )
        assert attachment_rows == 0
        assert blob_rows == 0
        assert await chat.list_attachments(owner_id, conversation_id) == []
    finally:
        await engine.dispose()


def test_corrupted_provider_cipher_is_chat_unavailable(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_corrupted_provider_cipher(postgres_dsn, tmp_path))


async def _exercise_corrupted_provider_cipher(
    dsn: str, tmp_path: Path
) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"corrupted provider cipher"
    try:
        attachment_id, _ref, key = await _seed_uploaded_attachment(
            sessions, chat, owner_id, conversation_id, data
        )
        await provider.write(key, b"corrupted ciphertext")
        with pytest.raises(ChatUnavailable):
            await chat.attachment_content(owner_id, attachment_id)
    finally:
        await engine.dispose()


def test_ephemeral_attachment_never_calls_file_storage(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_ephemeral_spy(postgres_dsn, tmp_path))


async def _exercise_ephemeral_spy(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, _conversation_id = await _seed(dsn)
    spy = _ProviderSpy(_provider(tmp_path))
    ephemeral = EphemeralConversationStore()
    routing = RoutingChat(sessions, cipher, ephemeral, file_storage=spy)
    data = b"temporary secret bytes"
    try:
        await routing.ephemeral_start(owner_id)
        temporary_conversation = await routing.active(owner_id)
        assert temporary_conversation.ephemeral is True
        parsed = parse_attachment(data, "secret.txt", "text/plain")
        view = await routing.create_attachment(
            owner_id,
            temporary_conversation.id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        assert view.persistence is False
        content, _view = await routing.attachment_content(owner_id, view.id)
        assert content == data
        await routing.delete_attachment(owner_id, view.id)
        await routing.ephemeral_stop(owner_id)
        assert spy.calls == []
        assert not (tmp_path / "files").exists()
    finally:
        await engine.dispose()
