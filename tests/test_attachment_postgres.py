"""PostgreSQL attachment persistence, expiry cleanup and deletion tests (FR-17, #33)."""

import asyncio
import logging
import struct
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from pda_attachments import parse_attachment
from pda_file_storage import (
    FileObjectMeta,
    FileStorageError,
    FileStorageErrorCode,
    SystemFileIOProvider,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.attachments import (
    BackfillResult,
    attachment_storage_key,
    backfill_legacy_attachment_blobs,
    blob_binding,
    name_binding,
    reap_pending_delete_blobs,
)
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
        delete_error: FileStorageErrorCode | None = None,
        delete_error_by_key: dict[str, FileStorageErrorCode] | None = None,
        cancel_write: bool = False,
        write_before_failure: bool = False,
        adapter_override: str | None = None,
        fingerprint_override: str | None = None,
        write_hook: Callable[[str, bytes], Awaitable[None]] | None = None,
    ) -> None:
        self._inner = inner
        self._read_error = read_error
        self._write_error = write_error
        self._delete_error = delete_error
        self._delete_error_by_key = delete_error_by_key
        self._cancel_write = cancel_write
        self._write_before_failure = write_before_failure
        self._adapter_override = adapter_override
        self._fingerprint_override = fingerprint_override
        self._write_hook = write_hook
        self.calls: list[tuple[str, str]] = []

    @property
    def adapter_type(self) -> str:
        return self._adapter_override or self._inner.adapter_type

    @property
    def fingerprint(self) -> str:
        return self._fingerprint_override or self._inner.fingerprint

    async def write(self, key: str, data: bytes) -> None:
        self.calls.append(("write", key))
        if self._write_hook is not None:
            await self._write_hook(key, data)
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
        code = (self._delete_error_by_key or {}).get(key, self._delete_error)
        if code is not None:
            raise FileStorageError(code)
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


async def _blob_row(sessions, ref: UUID) -> dict | None:
    async with sessions() as session:
        row = (
            (
                await session.execute(
                    select(attachment_blob).where(attachment_blob.c.ref == ref)
                )
            )
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None


async def _attachment_ref(sessions, attachment_id: UUID) -> UUID:
    async with sessions() as session:
        ref = await session.scalar(
            select(message_attachment.c.ref).where(
                message_attachment.c.id == attachment_id
            )
        )
    assert ref is not None
    return ref


async def _blob_count(sessions, owner_id: UUID) -> int:
    async with sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(attachment_blob)
            .where(attachment_blob.c.owner_id == owner_id)
        )
    return int(count or 0)


async def _provider_object_missing(
    provider: SystemFileIOProvider, key: str
) -> bool:
    try:
        await provider.read_bytes(key, max_bytes=4096)
    except FileStorageError as exc:
        return exc.code == "not_found"
    return False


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


async def _seed_legacy_blob(
    sessions,
    cipher: ChatCipher,
    owner_id: UUID,
    conversation_id: UUID,
    data: bytes,
    *,
    filename: str = "legacy.txt",
    with_attachment: bool = True,
    created_at: datetime | None = None,
) -> tuple[UUID, UUID, bytes, int]:
    attachment_id, ref = uuid4(), uuid4()
    ciphertext, key_version = cipher.encrypt_bytes(data, blob_binding(ref))
    blob_values: dict[str, object] = {
        "ref": ref,
        "owner_id": owner_id,
        "content_cipher": ciphertext,
        "key_version": key_version,
    }
    if created_at is not None:
        blob_values["created_at"] = created_at
    async with sessions() as session, session.begin():
        await session.execute(insert(attachment_blob).values(**blob_values))
        if with_attachment:
            filename_cipher, filename_version = cipher.encrypt(
                filename, name_binding(attachment_id)
            )
            await session.execute(
                insert(message_attachment).values(
                    id=attachment_id,
                    owner_id=owner_id,
                    conversation_id=conversation_id,
                    message_id=None,
                    ref=ref,
                    filename_cipher=filename_cipher,
                    filename_key_version=filename_version,
                    kind="text",
                    mime="text/plain",
                    size=len(data),
                    content_hash="0" * 64,
                    consent=True,
                    persistence=True,
                    status="uploaded",
                )
            )
    return attachment_id, ref, ciphertext, key_version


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
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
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
        ref = await _attachment_ref(sessions, view.id)
        key = attachment_storage_key(owner_id, ref)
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
            assert row["derived_cipher"] is None
            assert row["derived_key_version"] is None
            assert row["deleted_at"] is not None
        # Provider-backed blobs are marked pending_delete; the object stays
        # until the reaper retries outside the DB transaction.
        blob = await _blob_row(sessions, ref)
        assert blob is not None
        assert blob["storage_state"] == "pending_delete"
        assert blob["content_cipher"] is None
        assert blob["storage_key"] == key
        assert await provider.read_bytes(key, max_bytes=4096)
        reaped = await reap_pending_delete_blobs(sessions, provider)
        assert reaped.deleted == 1
        assert reaped.retried == 0
        assert await _blob_count(sessions, owner_id) == 0
        assert await _provider_object_missing(provider, key)
        assert (await reap_pending_delete_blobs(sessions, provider)).deleted == 0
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
        stale_ref = await _attachment_ref(sessions, stale.id)
        stale_key = attachment_storage_key(owner_id, stale_ref)
        result = await chat.cleanup_expired(owner_id, now)
        assert result.attachments_expired >= 1
        assert (await chat.get_attachment(owner_id, stale.id)).status == "expired"
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, stale.id)
        stale_blob = await _blob_row(sessions, stale_ref)
        assert stale_blob is not None
        assert stale_blob["storage_state"] == "pending_delete"
        assert await provider.read_bytes(stale_key, max_bytes=4096)
        assert (await reap_pending_delete_blobs(sessions, provider)).deleted == 1
        assert await _blob_count(sessions, owner_id) == 0
        assert await _provider_object_missing(provider, stale_key)

        # Manual deletion clears the original and derived text immediately.
        fresh = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        fresh_ref = await _attachment_ref(sessions, fresh.id)
        fresh_key = attachment_storage_key(owner_id, fresh_ref)
        deleted = await chat.delete_attachment(owner_id, fresh.id, now)
        assert deleted.status == "deleted"
        assert deleted.has_derived is False
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, fresh.id)
        fresh_blob = await _blob_row(sessions, fresh_ref)
        assert fresh_blob is not None
        assert fresh_blob["storage_state"] == "pending_delete"
        assert fresh_blob["content_cipher"] is None
        assert await provider.read_bytes(fresh_key, max_bytes=4096)
        assert (await reap_pending_delete_blobs(sessions, provider)).deleted == 1
        assert await _blob_count(sessions, owner_id) == 0
        assert await _provider_object_missing(provider, fresh_key)
        again = await chat.delete_attachment(owner_id, fresh.id, now)
        assert again.status == "deleted"

        # Deleting the conversation removes every attachment row; the blob
        # stays pending_delete until the reaper deletes the external object.
        remaining = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        remaining_ref = await _attachment_ref(sessions, remaining.id)
        remaining_key = attachment_storage_key(owner_id, remaining_ref)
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
        remaining_blob = await _blob_row(sessions, remaining_ref)
        assert remaining_blob is not None
        assert remaining_blob["storage_state"] == "pending_delete"
        assert await provider.read_bytes(remaining_key, max_bytes=4096)
        assert (await reap_pending_delete_blobs(sessions, provider)).deleted == 1
        assert await _blob_count(sessions, owner_id) == 0
        assert await _provider_object_missing(provider, remaining_key)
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
    provider = _provider(tmp_path)
    spy = _ProviderSpy(provider)
    chat = PostgresChat(sessions, cipher, file_storage=spy)
    try:
        data = b"transient document"
        parsed = parse_attachment(data, "temp.txt", "text/plain")
        transient = await chat.create_attachment(
            owner_id, conversation_id, parsed, data, consent=True, persistence=False
        )
        transient_ref = await _attachment_ref(sessions, transient.id)
        transient_key = attachment_storage_key(owner_id, transient_ref)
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
        # finish() only marks the blob pending_delete; no provider delete runs
        # inside the transaction.
        transient_blob = await _blob_row(sessions, transient_ref)
        assert transient_blob is not None
        assert transient_blob["storage_state"] == "pending_delete"
        assert transient_blob["content_cipher"] is None
        assert not any(op == "delete" for op, _key in spy.calls)
        assert await provider.read_bytes(transient_key, max_bytes=4096)
        reaped = await reap_pending_delete_blobs(sessions, provider)
        assert reaped.deleted == 1
        assert await _blob_row(sessions, transient_ref) is None
        assert await _provider_object_missing(provider, transient_key)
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


def test_reap_retries_failed_provider_delete_and_logs_safe_fields(
    postgres_dsn: str,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="pda_persistence.attachments")
    asyncio.run(_exercise_reap_failure_log(postgres_dsn, tmp_path, caplog))


async def _exercise_reap_failure_log(
    dsn: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    filename = "confidential-notes.txt"
    plaintext = "confidential-plaintext-payload"
    secret = "sk-reap-secret-never-logged"
    data = f"{plaintext} {secret}".encode()
    parsed = parse_attachment(data, filename, "text/plain")
    try:
        view = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        ref = await _attachment_ref(sessions, view.id)
        key = attachment_storage_key(owner_id, ref)
        await chat.delete_attachment(owner_id, view.id, datetime.now(UTC))
        failing = _ProviderSpy(provider, delete_error="unavailable")
        result = await reap_pending_delete_blobs(sessions, failing)
        assert result.deleted == 0
        assert result.retried == 1
        assert result.stale_cleaned == 0
        assert ("delete", key) in failing.calls
        blob = await _blob_row(sessions, ref)
        assert blob is not None
        assert blob["storage_state"] == "pending_delete"
        assert await provider.read_bytes(key, max_bytes=4096)
        log_text = caplog.text
        assert "attachment_reap_delete_failed" in log_text
        assert provider.adapter_type in log_text
        assert key in log_text
        assert "unavailable" in log_text
        assert filename not in log_text
        assert plaintext not in log_text
        assert secret not in log_text
        retry = await reap_pending_delete_blobs(sessions, provider)
        assert retry.deleted == 1
        assert retry.retried == 0
        assert await _blob_row(sessions, ref) is None
        assert await _provider_object_missing(provider, key)
    finally:
        await engine.dispose()


def test_reap_skips_storage_identity_mismatch_without_provider_calls(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_reap_identity_mismatch(postgres_dsn, tmp_path))


async def _exercise_reap_identity_mismatch(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"identity mismatch reap"
    parsed = parse_attachment(data, "mismatch.txt", "text/plain")
    try:
        view = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        ref = await _attachment_ref(sessions, view.id)
        key = attachment_storage_key(owner_id, ref)
        await chat.delete_attachment(owner_id, view.id, datetime.now(UTC))
        adapter_mismatch = _ProviderSpy(provider, adapter_override="s3_compatible")
        result = await reap_pending_delete_blobs(sessions, adapter_mismatch)
        assert result.deleted == 0
        assert result.retried == 0
        assert result.stale_cleaned == 0
        assert adapter_mismatch.calls == []
        fingerprint_mismatch = _ProviderSpy(
            provider, fingerprint_override="system_file_io:mismatch"
        )
        result = await reap_pending_delete_blobs(sessions, fingerprint_mismatch)
        assert result.deleted == 0
        assert result.retried == 0
        assert result.stale_cleaned == 0
        assert fingerprint_mismatch.calls == []
        result = await reap_pending_delete_blobs(sessions, None)
        assert result.deleted == 0
        assert result.retried == 0
        assert result.stale_cleaned == 0
        blob = await _blob_row(sessions, ref)
        assert blob is not None
        assert blob["storage_state"] == "pending_delete"
        assert await provider.read_bytes(key, max_bytes=4096)
        result = await reap_pending_delete_blobs(sessions, provider)
        assert result.deleted == 1
        assert await _blob_row(sessions, ref) is None
        assert await _provider_object_missing(provider, key)
    finally:
        await engine.dispose()


def test_reap_mismatched_rows_never_starve_active_provider_batch(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_reap_mismatch_starvation(postgres_dsn, tmp_path))


async def _exercise_reap_mismatch_starvation(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    now = datetime.now(UTC)
    data = b"starvation regression original"
    parsed = parse_attachment(data, "starve.txt", "text/plain")
    try:
        active_view = await chat.create_attachment(
            owner_id, conversation_id, parsed, data, consent=True, persistence=True
        )
        active_ref = await _attachment_ref(sessions, active_view.id)
        active_key = attachment_storage_key(owner_id, active_ref)
        await chat.delete_attachment(owner_id, active_view.id, now)
        mismatched: list[tuple[UUID, str]] = []
        for index in range(2):
            view = await chat.create_attachment(
                owner_id,
                conversation_id,
                parsed,
                data,
                consent=True,
                persistence=True,
            )
            ref = await _attachment_ref(sessions, view.id)
            key = attachment_storage_key(owner_id, ref)
            await chat.delete_attachment(owner_id, view.id, now)
            mismatched.append((ref, key))
        async with sessions() as session, session.begin():
            for index, (ref, _key) in enumerate(mismatched):
                await session.execute(
                    update(attachment_blob)
                    .where(attachment_blob.c.ref == ref)
                    .values(
                        storage_adapter="s3_compatible",
                        storage_fingerprint=f"s3_compatible:old-{index}",
                        created_at=now - timedelta(hours=2),
                    )
                )
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == active_ref)
                .values(created_at=now - timedelta(minutes=1))
            )
        spy = _ProviderSpy(provider)
        result = await reap_pending_delete_blobs(sessions, spy, batch_size=2, now=now)
        assert result.deleted == 1
        assert result.retried == 0
        assert result.stale_cleaned == 0
        assert spy.calls == [("delete", active_key)]
        assert await _blob_row(sessions, active_ref) is None
        assert await _provider_object_missing(provider, active_key)
        for ref, key in mismatched:
            blob = await _blob_row(sessions, ref)
            assert blob is not None
            assert blob["storage_state"] == "pending_delete"
            assert blob["storage_adapter"] == "s3_compatible"
            assert await provider.read_bytes(key, max_bytes=4096)
    finally:
        await engine.dispose()


def test_reap_cleans_stale_pending_uploads_and_keeps_fresh_and_attached(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_reap_stale_pending(postgres_dsn, tmp_path))


async def _exercise_reap_stale_pending(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    now = datetime.now(UTC)
    data = b"stale pending original"
    parsed = parse_attachment(data, "pending.txt", "text/plain")
    try:
        fresh = await chat.create_attachment(
            owner_id, conversation_id, parsed, data, consent=True, persistence=True
        )
        fresh_ref = await _attachment_ref(sessions, fresh.id)
        fresh_key = attachment_storage_key(owner_id, fresh_ref)
        stale = await chat.create_attachment(
            owner_id, conversation_id, parsed, data, consent=True, persistence=True
        )
        stale_ref = await _attachment_ref(sessions, stale.id)
        stale_key = attachment_storage_key(owner_id, stale_ref)
        attached = await chat.create_attachment(
            owner_id, conversation_id, parsed, data, consent=True, persistence=True
        )
        attached_ref = await _attachment_ref(sessions, attached.id)
        attached_key = attachment_storage_key(owner_id, attached_ref)
        await chat.submit(
            owner_id,
            uuid4(),
            "keep attached",
            uuid4(),
            attachment_ids=(attached.id,),
        )
        async with sessions() as session, session.begin():
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == fresh_ref)
                .values(storage_state="pending")
            )
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == stale_ref)
                .values(
                    storage_state="pending",
                    created_at=now - timedelta(hours=2),
                )
            )
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == attached_ref)
                .values(
                    storage_state="pending",
                    created_at=now - timedelta(hours=2),
                )
            )
        result = await reap_pending_delete_blobs(sessions, provider, now=now)
        assert result.deleted == 0
        assert result.retried == 0
        assert result.stale_cleaned == 1
        # Stale unattached pending upload and its object are cleaned.
        assert await _blob_row(sessions, stale_ref) is None
        assert await _provider_object_missing(provider, stale_key)
        async with sessions() as session:
            stale_attachment = await session.scalar(
                select(func.count())
                .select_from(message_attachment)
                .where(message_attachment.c.id == stale.id)
            )
        assert stale_attachment == 0
        # Fresh pending upload is untouched.
        fresh_blob = await _blob_row(sessions, fresh_ref)
        assert fresh_blob is not None
        assert fresh_blob["storage_state"] == "pending"
        assert await provider.read_bytes(fresh_key, max_bytes=4096)
        async with sessions() as session:
            fresh_attachment = await session.scalar(
                select(func.count())
                .select_from(message_attachment)
                .where(message_attachment.c.id == fresh.id)
            )
        assert fresh_attachment == 1
        # Stale pending blob still referenced by an attached row is skipped.
        attached_blob = await _blob_row(sessions, attached_ref)
        assert attached_blob is not None
        assert attached_blob["storage_state"] == "pending"
        assert await provider.read_bytes(attached_key, max_bytes=4096)
        async with sessions() as session:
            attached_row = await session.scalar(
                select(func.count())
                .select_from(message_attachment)
                .where(message_attachment.c.id == attached.id)
            )
        assert attached_row == 1
        again = await reap_pending_delete_blobs(sessions, provider, now=now)
        assert again.stale_cleaned == 0
        assert again.deleted == 0
        assert again.retried == 0
    finally:
        await engine.dispose()


def test_reap_stale_pending_delete_failure_transitions_and_retries(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_reap_stale_pending_failure(postgres_dsn, tmp_path))


async def _exercise_reap_stale_pending_failure(
    dsn: str, tmp_path: Path
) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    now = datetime.now(UTC)
    data = b"stale pending delete failure"
    parsed = parse_attachment(data, "pending-fail.txt", "text/plain")
    try:
        view = await chat.create_attachment(
            owner_id, conversation_id, parsed, data, consent=True, persistence=True
        )
        ref = await _attachment_ref(sessions, view.id)
        key = attachment_storage_key(owner_id, ref)
        async with sessions() as session, session.begin():
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == ref)
                .values(
                    storage_state="pending",
                    created_at=now - timedelta(hours=2),
                )
            )
        failing = _ProviderSpy(provider, delete_error="unavailable")
        result = await reap_pending_delete_blobs(sessions, failing, now=now)
        assert result.deleted == 0
        assert result.retried == 1
        assert result.stale_cleaned == 0
        blob = await _blob_row(sessions, ref)
        assert blob is not None
        assert blob["storage_state"] == "pending_delete"
        assert blob["content_cipher"] is None
        assert await provider.read_bytes(key, max_bytes=4096)
        async with sessions() as session:
            remaining = await session.scalar(
                select(func.count())
                .select_from(message_attachment)
                .where(message_attachment.c.id == view.id)
            )
        assert remaining == 0
        retry = await reap_pending_delete_blobs(sessions, provider, now=now)
        assert retry.deleted == 1
        assert retry.retried == 0
        assert await _blob_row(sessions, ref) is None
        assert await _provider_object_missing(provider, key)
    finally:
        await engine.dispose()


def test_legacy_db_only_rows_delete_immediately_without_provider_calls(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_legacy_immediate_delete(postgres_dsn, tmp_path))


async def _exercise_legacy_immediate_delete(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    spy = _ProviderSpy(provider)
    chat = PostgresChat(sessions, cipher, file_storage=spy)
    now = datetime.now(UTC)
    data = b"legacy immediate delete"
    try:
        async with sessions() as session, session.begin():
            expired_id, expired_ref = uuid4(), uuid4()
            expired_cipher, expired_version = cipher.encrypt_bytes(
                data, blob_binding(expired_ref)
            )
            await session.execute(
                insert(attachment_blob).values(
                    ref=expired_ref,
                    owner_id=owner_id,
                    content_cipher=expired_cipher,
                    key_version=expired_version,
                )
            )
            await session.execute(
                insert(message_attachment).values(
                    id=expired_id,
                    owner_id=owner_id,
                    conversation_id=conversation_id,
                    message_id=None,
                    ref=expired_ref,
                    kind="text",
                    mime="text/plain",
                    size=len(data),
                    content_hash="0" * 64,
                    consent=True,
                    persistence=True,
                    status="uploaded",
                    expires_at=now - timedelta(minutes=1),
                )
            )
            deleted_id, deleted_ref = uuid4(), uuid4()
            deleted_cipher, deleted_version = cipher.encrypt_bytes(
                data, blob_binding(deleted_ref)
            )
            await session.execute(
                insert(attachment_blob).values(
                    ref=deleted_ref,
                    owner_id=owner_id,
                    content_cipher=deleted_cipher,
                    key_version=deleted_version,
                )
            )
            await session.execute(
                insert(message_attachment).values(
                    id=deleted_id,
                    owner_id=owner_id,
                    conversation_id=conversation_id,
                    message_id=None,
                    ref=deleted_ref,
                    kind="text",
                    mime="text/plain",
                    size=len(data),
                    content_hash="0" * 64,
                    consent=True,
                    persistence=True,
                    status="uploaded",
                )
            )
        result = await chat.cleanup_expired(owner_id, now)
        assert result.attachments_expired >= 1
        assert await _blob_row(sessions, expired_ref) is None
        deleted = await chat.delete_attachment(owner_id, deleted_id, now)
        assert deleted.status == "deleted"
        assert await _blob_row(sessions, deleted_ref) is None
        assert spy.calls == []
    finally:
        await engine.dispose()


def test_upload_failure_with_delete_failure_leaves_pending_delete_for_reap(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_upload_delete_failure(postgres_dsn, tmp_path))


async def _exercise_upload_delete_failure(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    real = _provider(tmp_path)
    failing = _ProviderSpy(
        real,
        write_error="unavailable",
        delete_error="unavailable",
        write_before_failure=True,
    )
    chat = PostgresChat(sessions, cipher, file_storage=failing)
    data = b"upload failure with delete failure"
    parsed = parse_attachment(data, "fail-delete.txt", "text/plain")
    try:
        with pytest.raises(AttachmentStorageUnavailable):
            await chat.create_attachment(
                owner_id,
                conversation_id,
                parsed,
                data,
                consent=True,
                persistence=True,
            )
        write_keys = [key for op, key in failing.calls if op == "write"]
        assert len(write_keys) == 1
        key = write_keys[0]
        assert key.startswith(f"attachments/{owner_id}/")
        async with sessions() as session:
            attachment_rows = await session.scalar(
                select(func.count())
                .select_from(message_attachment)
                .where(message_attachment.c.owner_id == owner_id)
            )
        assert attachment_rows == 0
        assert await _blob_count(sessions, owner_id) == 1
        async with sessions() as session:
            blob = (
                (
                    await session.execute(
                        select(attachment_blob).where(
                            attachment_blob.c.owner_id == owner_id
                        )
                    )
                )
                .mappings()
                .one()
            )
        assert blob["storage_state"] == "pending_delete"
        assert blob["content_cipher"] is None
        assert blob["storage_key"] == key
        assert await real.read_bytes(key, max_bytes=4096)
        result = await reap_pending_delete_blobs(sessions, real)
        assert result.deleted == 1
        assert await _blob_count(sessions, owner_id) == 0
        assert await _provider_object_missing(real, key)
    finally:
        await engine.dispose()


def test_reap_respects_batch_size(postgres_dsn: str, tmp_path: Path) -> None:
    asyncio.run(_exercise_reap_batch_size(postgres_dsn, tmp_path))


async def _exercise_reap_batch_size(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"batch reap original"
    parsed = parse_attachment(data, "batch.txt", "text/plain")
    try:
        keys: list[str] = []
        for _index in range(3):
            view = await chat.create_attachment(
                owner_id,
                conversation_id,
                parsed,
                data,
                consent=True,
                persistence=True,
            )
            ref = await _attachment_ref(sessions, view.id)
            keys.append(attachment_storage_key(owner_id, ref))
            await chat.delete_attachment(owner_id, view.id, datetime.now(UTC))
        first = await reap_pending_delete_blobs(sessions, provider, batch_size=2)
        assert first.deleted == 2
        assert await _blob_count(sessions, owner_id) == 1
        second = await reap_pending_delete_blobs(sessions, provider, batch_size=2)
        assert second.deleted == 1
        assert await _blob_count(sessions, owner_id) == 0
        third = await reap_pending_delete_blobs(sessions, provider, batch_size=2)
        assert third.deleted == 0
        for key in keys:
            assert await _provider_object_missing(provider, key)
    finally:
        await engine.dispose()


def test_reap_continues_when_one_provider_delete_fails(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_reap_partial_failure(postgres_dsn, tmp_path))


async def _exercise_reap_partial_failure(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"partial failure reap original"
    parsed = parse_attachment(data, "partial.txt", "text/plain")
    try:
        keys: list[str] = []
        for _index in range(3):
            view = await chat.create_attachment(
                owner_id,
                conversation_id,
                parsed,
                data,
                consent=True,
                persistence=True,
            )
            ref = await _attachment_ref(sessions, view.id)
            keys.append(attachment_storage_key(owner_id, ref))
            await chat.delete_attachment(owner_id, view.id, datetime.now(UTC))
        fail_key = keys[1]
        spy = _ProviderSpy(provider, delete_error_by_key={fail_key: "unavailable"})
        result = await reap_pending_delete_blobs(sessions, spy)
        assert result.deleted == 2
        assert result.retried == 1
        assert await _blob_count(sessions, owner_id) == 1
        async with sessions() as session:
            remaining = (
                (
                    await session.execute(
                        select(attachment_blob).where(
                            attachment_blob.c.owner_id == owner_id
                        )
                    )
                )
                .mappings()
                .one()
            )
        assert remaining["storage_key"] == fail_key
        assert remaining["storage_state"] == "pending_delete"
        for key in keys:
            if key == fail_key:
                assert await provider.read_bytes(key, max_bytes=4096)
            else:
                assert await _provider_object_missing(provider, key)
        retry = await reap_pending_delete_blobs(sessions, provider)
        assert retry.deleted == 1
        assert await _blob_count(sessions, owner_id) == 0
        assert await _provider_object_missing(provider, fail_key)
    finally:
        await engine.dispose()


def test_backfill_migrates_legacy_blobs_in_batches_and_is_idempotent(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_backfill_batches(postgres_dsn, tmp_path))


async def _exercise_backfill_batches(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    try:
        seeded: list[tuple[UUID, UUID, bytes, bytes, int]] = []
        base = datetime.now(UTC)
        for index in range(3):
            data = f"legacy batch original {index}".encode()
            attachment_id, ref, ciphertext, key_version = await _seed_legacy_blob(
                sessions,
                cipher,
                owner_id,
                conversation_id,
                data,
                filename=f"legacy-{index}.txt",
                created_at=base + timedelta(seconds=index),
            )
            seeded.append((attachment_id, ref, data, ciphertext, key_version))
        first = await backfill_legacy_attachment_blobs(
            sessions, provider, batch_size=2
        )
        assert first == BackfillResult(migrated=2, skipped=0, failed=0)
        second = await backfill_legacy_attachment_blobs(
            sessions, provider, batch_size=2
        )
        assert second == BackfillResult(migrated=1, skipped=0, failed=0)
        for attachment_id, ref, data, ciphertext, key_version in seeded:
            key = attachment_storage_key(owner_id, ref)
            blob = await _blob_row(sessions, ref)
            assert blob is not None
            assert blob["storage_adapter"] == provider.adapter_type
            assert blob["storage_key"] == key
            assert blob["storage_fingerprint"] == provider.fingerprint
            assert blob["storage_state"] == "stored"
            assert bytes(blob["content_cipher"]) == ciphertext
            assert blob["key_version"] == key_version
            assert await provider.read_bytes(key, max_bytes=4096) == ciphertext
            content, view = await chat.attachment_content(owner_id, attachment_id)
            assert content == data
            assert view.id == attachment_id
        third = await backfill_legacy_attachment_blobs(
            sessions, provider, batch_size=2
        )
        assert third == BackfillResult(migrated=0, skipped=0, failed=0)
    finally:
        await engine.dispose()


def test_backfill_failure_leaves_legacy_rows_and_retries(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_backfill_retry(postgres_dsn, tmp_path))


async def _exercise_backfill_retry(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    try:
        seeded: list[tuple[UUID, bytes]] = []
        for index in range(2):
            _attachment_id, ref, ciphertext, _version = await _seed_legacy_blob(
                sessions,
                cipher,
                owner_id,
                conversation_id,
                f"legacy retry {index}".encode(),
                with_attachment=False,
            )
            seeded.append((ref, ciphertext))
        failing = _ProviderSpy(provider, write_error="unavailable")
        failed = await backfill_legacy_attachment_blobs(sessions, failing)
        assert failed == BackfillResult(migrated=0, skipped=0, failed=2)
        for ref, ciphertext in seeded:
            blob = await _blob_row(sessions, ref)
            assert blob is not None
            assert blob["storage_adapter"] is None
            assert blob["storage_key"] is None
            assert blob["storage_fingerprint"] is None
            assert blob["storage_state"] == "stored"
            assert bytes(blob["content_cipher"]) == ciphertext
        migrated = await backfill_legacy_attachment_blobs(sessions, provider)
        assert migrated == BackfillResult(migrated=2, skipped=0, failed=0)
        for ref, ciphertext in seeded:
            key = attachment_storage_key(owner_id, ref)
            blob = await _blob_row(sessions, ref)
            assert blob is not None
            assert blob["storage_key"] == key
            assert await provider.read_bytes(key, max_bytes=4096) == ciphertext
        spy = _ProviderSpy(provider)
        again = await backfill_legacy_attachment_blobs(sessions, spy)
        assert again == BackfillResult(migrated=0, skipped=0, failed=0)
        assert spy.calls == []
    finally:
        await engine.dispose()


def test_backfill_failure_logs_only_safe_fields(
    postgres_dsn: str,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="pda_persistence.attachments")
    asyncio.run(_exercise_backfill_safe_log(postgres_dsn, tmp_path, caplog))


async def _exercise_backfill_safe_log(
    dsn: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    filename = "confidential-backfill.txt"
    plaintext = "confidential-backfill-plaintext"
    secret = "sk-backfill-secret-never-logged"
    data = f"{plaintext} {secret}".encode()
    try:
        _attachment_id, ref, ciphertext, _version = await _seed_legacy_blob(
            sessions, cipher, owner_id, conversation_id, data, filename=filename
        )
        key = attachment_storage_key(owner_id, ref)
        failing = _ProviderSpy(provider, write_error="unavailable")
        result = await backfill_legacy_attachment_blobs(sessions, failing)
        assert result == BackfillResult(migrated=0, skipped=0, failed=1)
        log_text = caplog.text
        assert "attachment_backfill_write_failed" in log_text
        assert provider.adapter_type in log_text
        assert key in log_text
        assert "unavailable" in log_text
        assert filename not in log_text
        assert plaintext not in log_text
        assert secret not in log_text
        assert ciphertext.hex() not in log_text
    finally:
        await engine.dispose()


def test_backfill_noop_without_provider_or_legacy_rows(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_backfill_noop(postgres_dsn, tmp_path))


async def _exercise_backfill_noop(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    try:
        assert await backfill_legacy_attachment_blobs(sessions, None) == (
            BackfillResult()
        )
        _attachment_id, ref, _ciphertext, _version = await _seed_legacy_blob(
            sessions,
            cipher,
            owner_id,
            conversation_id,
            b"noop legacy original",
            with_attachment=False,
        )
        assert await backfill_legacy_attachment_blobs(sessions, None) == (
            BackfillResult()
        )
        blob = await _blob_row(sessions, ref)
        assert blob is not None
        assert blob["storage_adapter"] is None
        assert blob["storage_state"] == "stored"
        # Remove the legacy row so only a provider-backed row remains.
        async with sessions() as session, session.begin():
            await session.execute(
                delete(attachment_blob).where(attachment_blob.c.ref == ref)
            )
        parsed = parse_attachment(b"provider original", "provider.txt", "text/plain")
        await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            b"provider original",
            consent=True,
            persistence=True,
        )
        spy = _ProviderSpy(provider)
        assert await backfill_legacy_attachment_blobs(sessions, spy) == (
            BackfillResult()
        )
        assert spy.calls == []
    finally:
        await engine.dispose()


def test_backfill_deletes_orphan_object_when_row_deleted_during_write(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_backfill_row_deleted(postgres_dsn, tmp_path))


async def _exercise_backfill_row_deleted(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    try:
        _attachment_id, ref, _ciphertext, _version = await _seed_legacy_blob(
            sessions,
            cipher,
            owner_id,
            conversation_id,
            b"deleted during write original",
            with_attachment=False,
        )
        key = attachment_storage_key(owner_id, ref)

        async def delete_row(_key: str, _data: bytes) -> None:
            async with sessions() as session, session.begin():
                await session.execute(
                    delete(attachment_blob).where(attachment_blob.c.ref == ref)
                )

        hooked = _ProviderSpy(provider, write_hook=delete_row)
        result = await backfill_legacy_attachment_blobs(sessions, hooked)
        assert result == BackfillResult(migrated=0, skipped=1, failed=0)
        assert await _blob_row(sessions, ref) is None
        assert ("delete", key) in hooked.calls
        assert await _provider_object_missing(provider, key)
    finally:
        await engine.dispose()


def test_backfill_keeps_object_when_concurrent_backfill_wins(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_backfill_concurrent_winner(postgres_dsn, tmp_path))


async def _exercise_backfill_concurrent_winner(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    try:
        _attachment_id, ref, ciphertext, _version = await _seed_legacy_blob(
            sessions,
            cipher,
            owner_id,
            conversation_id,
            b"concurrent winner original",
            with_attachment=False,
        )
        key = attachment_storage_key(owner_id, ref)

        async def claim_row(_key: str, _data: bytes) -> None:
            async with sessions() as session, session.begin():
                await session.execute(
                    update(attachment_blob)
                    .where(attachment_blob.c.ref == ref)
                    .values(
                        storage_adapter=provider.adapter_type,
                        storage_key=key,
                        storage_fingerprint=provider.fingerprint,
                        storage_state="stored",
                    )
                )

        hooked = _ProviderSpy(provider, write_hook=claim_row)
        result = await backfill_legacy_attachment_blobs(sessions, hooked)
        assert result == BackfillResult(migrated=0, skipped=1, failed=0)
        assert ("delete", key) not in hooked.calls
        assert await provider.read_bytes(key, max_bytes=4096) == ciphertext
        blob = await _blob_row(sessions, ref)
        assert blob is not None
        assert blob["storage_adapter"] == provider.adapter_type
        assert blob["storage_key"] == key
        assert blob["storage_fingerprint"] == provider.fingerprint
        assert blob["storage_state"] == "stored"
    finally:
        await engine.dispose()


def test_backfill_skips_pending_delete_row_and_reaper_cleans_it(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_backfill_pending_delete(postgres_dsn, tmp_path))


async def _exercise_backfill_pending_delete(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    try:
        _attachment_id, ref, ciphertext, _version = await _seed_legacy_blob(
            sessions,
            cipher,
            owner_id,
            conversation_id,
            b"detached during write original",
            with_attachment=False,
        )
        key = attachment_storage_key(owner_id, ref)

        async def detach_row(_key: str, _data: bytes) -> None:
            async with sessions() as session, session.begin():
                await session.execute(
                    update(attachment_blob)
                    .where(attachment_blob.c.ref == ref)
                    .values(
                        storage_adapter=provider.adapter_type,
                        storage_key=key,
                        storage_fingerprint=provider.fingerprint,
                        storage_state="pending_delete",
                    )
                )

        hooked = _ProviderSpy(provider, write_hook=detach_row)
        result = await backfill_legacy_attachment_blobs(sessions, hooked)
        assert result == BackfillResult(migrated=0, skipped=1, failed=0)
        assert ("delete", key) not in hooked.calls
        assert await provider.read_bytes(key, max_bytes=4096) == ciphertext
        blob = await _blob_row(sessions, ref)
        assert blob is not None
        assert blob["storage_state"] == "pending_delete"
        reaped = await reap_pending_delete_blobs(sessions, provider)
        assert reaped.deleted == 1
        assert await _blob_row(sessions, ref) is None
        assert await _provider_object_missing(provider, key)
    finally:
        await engine.dispose()


class _UpdateFailingSession:
    """AsyncSession proxy that raises on the first attachment_blob UPDATE."""

    def __init__(self, session, owner) -> None:
        self._session = session
        self._owner = owner

    async def __aenter__(self):
        await self._session.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return await self._session.__aexit__(exc_type, exc, tb)

    def begin(self):
        return self._session.begin()

    async def execute(self, statement, *args, **kwargs):
        if self._owner.fail_update and getattr(statement, "is_update", False):
            self._owner.fail_update = False
            self._owner.update_attempts += 1
            raise RuntimeError("simulated backfill update failure")
        return await self._session.execute(statement, *args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._session, name)


class _UpdateFailingSessionFactory:
    """Wrap a session factory to fail one backfill CAS update after the write."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.fail_update = True
        self.update_attempts = 0

    def __call__(self) -> _UpdateFailingSession:
        return _UpdateFailingSession(self._inner(), self)


def test_backfill_update_failure_resumes_without_duplicate_objects(
    postgres_dsn: str,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="pda_persistence.attachments")
    asyncio.run(_exercise_backfill_update_failure(postgres_dsn, tmp_path, caplog))


async def _exercise_backfill_update_failure(
    dsn: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    filename = "confidential-update-failure.txt"
    plaintext = "confidential-update-failure-plaintext"
    secret = "sk-update-secret-never-logged"
    data = f"{plaintext} {secret}".encode()
    try:
        attachment_id, ref, ciphertext, _version = await _seed_legacy_blob(
            sessions, cipher, owner_id, conversation_id, data, filename=filename
        )
        key = attachment_storage_key(owner_id, ref)
        failing_sessions = _UpdateFailingSessionFactory(sessions)
        interrupted = await backfill_legacy_attachment_blobs(
            failing_sessions, provider
        )
        assert failing_sessions.update_attempts == 1
        assert interrupted == BackfillResult(migrated=0, skipped=0, failed=1)
        # The provider write completed before the DB CAS update failed, so the
        # object is already on disk while the row is still legacy.
        assert await provider.read_bytes(key, max_bytes=4096) == ciphertext
        blob = await _blob_row(sessions, ref)
        assert blob is not None
        assert blob["storage_adapter"] is None
        assert blob["storage_key"] is None
        assert blob["storage_fingerprint"] is None
        assert blob["storage_state"] == "stored"
        assert bytes(blob["content_cipher"]) == ciphertext
        log_text = caplog.text
        assert "attachment_backfill_update_failed" in log_text
        assert provider.adapter_type in log_text
        assert key in log_text
        assert "RuntimeError" in log_text
        assert filename not in log_text
        assert plaintext not in log_text
        assert secret not in log_text
        assert ciphertext.hex() not in log_text

        # A later run resumes cleanly over the already-written object.
        resumed = await backfill_legacy_attachment_blobs(sessions, provider)
        assert resumed == BackfillResult(migrated=1, skipped=0, failed=0)
        stored = await _blob_row(sessions, ref)
        assert stored is not None
        assert stored["storage_adapter"] == provider.adapter_type
        assert stored["storage_key"] == key
        assert stored["storage_fingerprint"] == provider.fingerprint
        assert stored["storage_state"] == "stored"
        files = sorted(
            path.relative_to(tmp_path / "files").as_posix()
            for path in (tmp_path / "files").rglob("*")
            if path.is_file()
        )
        assert files == [f"attachments/{owner_id}/{ref}"]
        content, view = await chat.attachment_content(owner_id, attachment_id)
        assert content == data
        assert view.id == attachment_id
    finally:
        await engine.dispose()


def test_backfilled_attachment_compat_read_falls_back_to_db_cipher(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_backfill_compat(postgres_dsn, tmp_path))


async def _exercise_backfill_compat(dsn: str, tmp_path: Path) -> None:
    engine, sessions, cipher, owner_id, conversation_id = await _seed(dsn)
    provider = _provider(tmp_path)
    chat = PostgresChat(sessions, cipher, file_storage=provider)
    data = b"backfilled compat original"
    try:
        attachment_id, ref, _ciphertext, _version = await _seed_legacy_blob(
            sessions, cipher, owner_id, conversation_id, data
        )
        result = await backfill_legacy_attachment_blobs(sessions, provider)
        assert result == BackfillResult(migrated=1, skipped=0, failed=0)
        key = attachment_storage_key(owner_id, ref)
        assert (await chat.attachment_content(owner_id, attachment_id))[0] == data
        await provider.delete(key)
        content, view = await chat.attachment_content(owner_id, attachment_id)
        assert content == data
        assert view.id == attachment_id
        async with sessions() as session, session.begin():
            await session.execute(
                update(attachment_blob)
                .where(attachment_blob.c.ref == ref)
                .values(storage_adapter="s3_compatible")
            )
        with pytest.raises(AttachmentGone):
            await chat.attachment_content(owner_id, attachment_id)
    finally:
        await engine.dispose()
