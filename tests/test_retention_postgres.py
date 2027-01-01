import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select, update

from pda_attachments import parse_attachment
from pda_file_storage import FileStorageError, SystemFileIOProvider
from pda_memory import MemoryEngine, MemoryProposal, MemorySource
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.attachments import (
    attachment_storage_key,
    reap_pending_delete_blobs,
)
from pda_persistence.chat import ChatConflict
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.memory import PostgresMemoryStore
from pda_persistence.postgres import PostgresChat
from pda_persistence.retention import PostgresRetentionStore
from pda_persistence.routing import RoutingChat
from pda_persistence.schema import (
    attachment_blob,
    chat_job,
    chat_submission,
    conversation,
    deletion_tombstone,
    message,
    message_attachment,
    message_part,
    outbox,
    owner,
    persona,
    persona_traits,
)
from pda_persistence.settings import ChatCipher


def test_postgres_retention_cleanup_archive_delete_and_ephemeral(
    postgres_dsn: str,
) -> None:
    dsn = postgres_dsn
    asyncio.run(exercise(dsn))


async def exercise(dsn: str) -> None:
    url = dsn
    assert await apply_migrations(url, Path("migrations")) != []
    owner_id, persona_id = uuid4(), uuid4()
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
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
                    id=uuid4(), owner_id=owner_id, persona_id=persona_id
                )
            )
        chat = PostgresChat(sessions, cipher)
        retention = PostgresRetentionStore(sessions)
        default = await retention.get(owner_id)
        assert default.retention_days == 30
        assert default.version == 0

        # New originals receive expires_at from the selected retention period.
        turn = await chat.submit(owner_id, uuid4(), "synthetic original", uuid4())
        claim = await chat.claim(owner_id, uuid4())
        assert claim is not None
        await chat.finish(claim, "chat.completed", reply="synthetic reply")
        messages = await chat.messages(owner_id, 0, 10)
        assert len(messages) == 2
        assert messages[0].expires_at is not None
        assert abs(
            (messages[0].expires_at - messages[0].created_at) - timedelta(days=30)
        ) < timedelta(seconds=10)

        policy = await retention.set(
            owner_id,
            retention_days=7,
            archive_days=1,
            expected_version=0,
            now=now,
        )
        assert policy.version == 1
        messages = await chat.messages(owner_id, 0, 10)
        expires_at = messages[0].expires_at
        assert expires_at is not None
        assert abs(
            (expires_at - messages[0].created_at) - timedelta(days=7)
        ) < timedelta(seconds=10)
        assert await chat.recalculate_expiry(owner_id, 7, now) == 2

        memory_engine = MemoryEngine(
            PostgresMemoryStore(sessions, cipher), clock=lambda: now
        )
        created = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content="User prefers synthetic tea.",
                sources=(
                    MemorySource(
                        source_kind="conversation",
                        conversation_id=turn.conversation_id,
                        turn_id=turn.id,
                        source_time=now,
                        citation_label="conversation turn",
                    ),
                ),
            ),
            actor="user",
            now=now,
        )
        assert created.memory is not None
        memory_id = created.memory.id

        # TTL cleanup removes original text but keeps the extracted memory and
        # flags its provenance as source_deleted.
        later = datetime.now(UTC) + timedelta(days=8)
        result = await chat.cleanup_expired(owner_id, later)
        assert result.messages_expired == 2
        assert result.conversations_archived == 1
        async with sessions() as session:
            remaining_receipts = (
                await session.execute(
                    select(func.count())
                    .select_from(chat_submission)
                    .where(chat_submission.c.owner_id == owner_id)
                )
            ).scalar_one()
            assert remaining_receipts == 0
            stale = (
                (
                    await session.execute(
                        select(conversation.c.status, conversation.c.active).where(
                            conversation.c.id == turn.conversation_id
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert stale is not None
            assert stale["status"] == "archived"
            assert stale["active"] is False
        expired = await chat.messages(owner_id, 0, 10)
        assert all(item.expired and item.text == "" for item in expired)
        kept = await memory_engine.get(owner_id, memory_id)
        assert kept.status == "active"
        assert kept.sources[0].source_deleted is True

        # Memory deletion propagates revisions, links, tombstone and outbox.
        deleted = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                op="delete",
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                existing_id=memory_id,
                expected_version=kept.version,
            ),
            actor="user",
            now=later,
        )
        assert deleted.applied is True
        assert await memory_engine.history(owner_id, memory_id) == []
        async with sessions() as session:
            tombstone = (
                (
                    await session.execute(
                        select(deletion_tombstone.c.propagation_state).where(
                            deletion_tombstone.c.entity_type == "memory",
                            deletion_tombstone.c.entity_id == memory_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert tombstone is not None
            assert tombstone["propagation_state"] == "propagated"
            event = (
                (
                    await session.execute(
                        select(outbox.c.topic).where(outbox.c.entity_id == memory_id)
                    )
                )
                .mappings()
                .first()
            )
            assert event is not None
            assert event["topic"] == "memory.deleted"

        # Archiving the active conversation starts a fresh active one.
        active = await chat.active(owner_id)
        archived = await chat.archive_conversation(owner_id, active.id, later)
        assert archived.status == "archived"
        assert archived.active is False
        new_active = await chat.active(owner_id)
        assert new_active.id != active.id
        assert new_active.active is True

        # Manual deletion removes originals, records tombstone/outbox and keeps
        # a single active conversation.
        await chat.delete_conversation(owner_id, new_active.id, later)
        replacement = await chat.active(owner_id)
        assert replacement.id != new_active.id
        async with sessions() as session:
            tombstone = (
                (
                    await session.execute(
                        select(deletion_tombstone.c.propagation_state).where(
                            deletion_tombstone.c.entity_type == "conversation",
                            deletion_tombstone.c.entity_id == new_active.id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert tombstone is not None
            assert tombstone["propagation_state"] == "propagated"
            event = (
                (
                    await session.execute(
                        select(outbox.c.topic).where(
                            outbox.c.entity_id == new_active.id
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert event is not None
            assert event["topic"] == "conversation.deleted"

        # Temporary turns route through memory and never insert durable rows.
        routing = RoutingChat(sessions, cipher, EphemeralConversationStore())
        async with sessions() as session:
            conversations_before = (
                await session.execute(select(func.count()).select_from(conversation))
            ).scalar_one()
            messages_before = (
                await session.execute(select(func.count()).select_from(message))
            ).scalar_one()
        status = await routing.ephemeral_start(owner_id)
        assert status.active is True
        temp_turn = await routing.submit(owner_id, uuid4(), "temporary text", uuid4())
        temp_claim = await routing.claim(owner_id, uuid4())
        assert temp_claim is not None and temp_claim.ephemeral is True
        assert temp_claim.turn.id == temp_turn.id
        await routing.finish(temp_claim, "chat.completed", reply="temporary reply")
        async with sessions() as session:
            assert (
                await session.execute(select(func.count()).select_from(conversation))
            ).scalar_one() == conversations_before
            assert (
                await session.execute(select(func.count()).select_from(message))
            ).scalar_one() == messages_before
        assert (await routing.active(owner_id)).ephemeral is True
        assert [m.text for m in await routing.messages(owner_id, 0, 10)] == [
            "temporary text",
            "temporary reply",
        ]

        stopped = await routing.ephemeral_stop(owner_id)
        assert stopped.active is False
        assert (await routing.active(owner_id)).id == replacement.id
    finally:
        await engine.dispose()


def test_postgres_retention_cleanup_batches_large_expired_sets(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(_exercise_batched_cleanup(postgres_dsn, monkeypatch))


async def _exercise_batched_cleanup(dsn: str, monkeypatch) -> None:
    url = dsn
    assert await apply_migrations(url, Path("migrations")) != []
    owner_id, persona_id = uuid4(), uuid4()
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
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
                    id=uuid4(), owner_id=owner_id, persona_id=persona_id
                )
            )
        chat = PostgresChat(sessions, cipher)
        for index in range(5):
            await chat.submit(owner_id, uuid4(), f"synthetic {index}", uuid4())
        messages = await chat.messages(owner_id, 0, 20)
        assert len(messages) == 5
        conversation_id = messages[0].conversation_id
        assert conversation_id is not None
        message_ids = [item.id for item in messages]
        refs: list = []
        async with sessions() as session, session.begin():
            for message_id in message_ids:
                await session.execute(
                    insert(message_part).values(
                        id=uuid4(),
                        message_id=message_id,
                        position=0,
                        part_type="text",
                        text_or_ref_cipher=b"x",
                        key_version=1,
                    )
                )
                ref = uuid4()
                refs.append(ref)
                await session.execute(
                    insert(attachment_blob).values(
                        ref=ref,
                        owner_id=owner_id,
                        content_cipher=b"x",
                        key_version=1,
                    )
                )
                await session.execute(
                    insert(message_attachment).values(
                        id=uuid4(),
                        owner_id=owner_id,
                        conversation_id=conversation_id,
                        message_id=message_id,
                        ref=ref,
                        kind="text",
                        mime="text/plain",
                        size=1,
                        content_hash="synthetic",
                        consent=True,
                        persistence=True,
                        status="attached",
                    )
                )
        monkeypatch.setattr("pda_persistence.postgres.RETENTION_BATCH_SIZE", 2)
        later = datetime.now(UTC) + timedelta(days=31)
        result = await chat.cleanup_expired(owner_id, later)
        assert result.messages_expired == 5
        assert result.attachments_expired == 5
        async with sessions() as session:
            remaining_parts = (
                await session.execute(
                    select(func.count())
                    .select_from(message_part)
                    .where(message_part.c.message_id.in_(message_ids))
                )
            ).scalar_one()
            remaining_blobs = (
                await session.execute(
                    select(func.count())
                    .select_from(attachment_blob)
                    .where(attachment_blob.c.ref.in_(refs))
                )
            ).scalar_one()
        assert remaining_parts == 0
        assert remaining_blobs == 0
        expired = await chat.messages(owner_id, 0, 20)
        assert all(item.expired for item in expired)
    finally:
        await engine.dispose()


def test_postgres_retention_cleanup_reaps_provider_attachments(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_provider_attachment_cleanup(postgres_dsn, tmp_path))


async def _exercise_provider_attachment_cleanup(
    dsn: str, tmp_path: Path
) -> None:
    assert await apply_migrations(dsn, Path("migrations")) != []
    owner_id, persona_id, conversation_id = uuid4(), uuid4(), uuid4()
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    provider = SystemFileIOProvider(str(tmp_path / "files"))
    try:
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
        chat = PostgresChat(sessions, cipher, file_storage=provider)
        data = b"retention provider original"
        parsed = parse_attachment(data, "retention.txt", "text/plain")
        view = await chat.create_attachment(
            owner_id,
            conversation_id,
            parsed,
            data,
            consent=True,
            persistence=True,
        )
        async with sessions() as session:
            ref = await session.scalar(
                select(message_attachment.c.ref).where(
                    message_attachment.c.id == view.id
                )
            )
        assert ref is not None
        key = attachment_storage_key(owner_id, ref)
        turn = await chat.submit(
            owner_id,
            uuid4(),
            "read the attachment",
            uuid4(),
            attachment_ids=(view.id,),
        )
        claim = await chat.claim(owner_id, uuid4())
        assert claim is not None
        await chat.finish(claim, "chat.completed", reply="done")
        now = datetime.now(UTC)
        async with sessions() as session, session.begin():
            await session.execute(
                update(message)
                .where(message.c.turn_id == turn.id, message.c.role == "user")
                .values(expires_at=now - timedelta(minutes=1))
            )
        result = await chat.cleanup_expired(owner_id, now)
        assert result.attachments_expired >= 1
        async with sessions() as session:
            blob = (
                (
                    await session.execute(
                        select(attachment_blob).where(attachment_blob.c.ref == ref)
                    )
                )
                .mappings()
                .first()
            )
        assert blob is not None
        assert blob["storage_state"] == "pending_delete"
        assert blob["content_cipher"] is None
        # Cleanup never calls the provider delete; the object is still there.
        assert await provider.read_bytes(key, max_bytes=4096)
        reaped = await reap_pending_delete_blobs(sessions, provider)
        assert reaped.deleted == 1
        assert reaped.retried == 0
        async with sessions() as session:
            remaining = await session.scalar(
                select(func.count())
                .select_from(attachment_blob)
                .where(attachment_blob.c.owner_id == owner_id)
            )
        assert remaining == 0
        with pytest.raises(FileStorageError) as missing:
            await provider.read_bytes(key, max_bytes=4096)
        assert missing.value.code == "not_found"
    finally:
        await engine.dispose()


def test_postgres_retention_set_rolls_back_when_recalculation_fails(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(_exercise_retention_rollback(postgres_dsn, monkeypatch))


async def _exercise_retention_rollback(dsn: str, monkeypatch) -> None:
    url = dsn
    assert await apply_migrations(url, Path("migrations")) != []
    owner_id = uuid4()
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresRetentionStore(sessions)

        async def fail_recalculation(*_args, **_kwargs) -> int:
            raise RuntimeError("recalculation failed")

        monkeypatch.setattr(
            "pda_persistence.postgres.recalculate_expiry_in_session",
            fail_recalculation,
        )
        with pytest.raises(RuntimeError, match="recalculation failed"):
            await store.set(
                owner_id,
                retention_days=7,
                archive_days=None,
                expected_version=0,
                now=datetime.now(UTC),
            )
        policy = await store.get(owner_id)
        assert policy.version == 0
        assert policy.retention_days == 30
    finally:
        await engine.dispose()


def test_postgres_retention_resend_after_receipt_and_message_expiry_conflicts(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_resend_after_expiry(postgres_dsn))


async def _exercise_resend_after_expiry(dsn: str) -> None:
    url = dsn
    assert await apply_migrations(url, Path("migrations")) != []
    owner_id, persona_id = uuid4(), uuid4()
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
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
                    id=uuid4(), owner_id=owner_id, persona_id=persona_id
                )
            )
        chat = PostgresChat(sessions, cipher)
        key = uuid4()
        turn = await chat.submit(owner_id, key, "synthetic original", uuid4())
        claim = await chat.claim(owner_id, uuid4())
        assert claim is not None
        await chat.finish(claim, "chat.completed", reply="synthetic reply")

        later = datetime.now(UTC) + timedelta(days=31)
        result = await chat.cleanup_expired(owner_id, later)
        assert result.messages_expired == 2

        async with sessions() as session:
            receipt_count = (
                await session.execute(
                    select(func.count())
                    .select_from(chat_submission)
                    .where(
                        chat_submission.c.owner_id == owner_id,
                        chat_submission.c.idempotency_key == key,
                    )
                )
            ).scalar_one()
            user_message = (
                await session.execute(
                    select(message.c.content_cipher, message.c.key_version).where(
                        message.c.turn_id == turn.id,
                        message.c.role == "user",
                    )
                )
            ).one()
        assert receipt_count == 0
        assert user_message.content_cipher is None
        assert user_message.key_version is None

        with pytest.raises(ChatConflict):
            await chat.submit(owner_id, key, "synthetic original", uuid4())

        async with sessions() as session:
            jobs = (
                await session.execute(
                    select(func.count())
                    .select_from(chat_job)
                    .where(chat_job.c.idempotency_key == key)
                )
            ).scalar_one()
            receipts = (
                await session.execute(
                    select(func.count())
                    .select_from(chat_submission)
                    .where(
                        chat_submission.c.owner_id == owner_id,
                        chat_submission.c.idempotency_key == key,
                    )
                )
            ).scalar_one()
        assert jobs == 1
        assert receipts == 0
    finally:
        await engine.dispose()
