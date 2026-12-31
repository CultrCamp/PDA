"""Deletion propagation observability (LOG-36, issue #274)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import MemoryCaptureSink
from pda_memory import (
    KnowledgeDocumentInput,
    KnowledgeIndexingService,
    MemoryConflict,
    MemoryEngine,
    MemoryProposal,
    MemorySource,
    MemoryUnavailable,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.chat import ChatMissing, ChatUnavailable
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.knowledge_store import PostgresKnowledgeStore
from pda_persistence.memory import PostgresMemoryStore
from pda_persistence.postgres import PostgresChat
from pda_persistence.schema import (
    chat_job,
    conversation,
    knowledge_document,
    message,
    owner,
    persona,
)
from pda_persistence.settings import ChatCipher

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
ALLOWED_FIELDS = frozenset(
    {"stage", "outcome", "count", "external_deletion_guaranteed"}
)
ALLOWED_OUTCOMES = frozenset({"completed", "failed", "unsupported"})
FORBIDDEN_CLAIMS = (
    "external_provider_deleted",
    "provider_deleted",
    "external_deletion",
    "provider_deletion",
    "backup_deleted",
    "backup_deletion",
    "all_backups_deleted",
    "immediate_backup",
)


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()


@pytest.fixture
def capture() -> Iterator[tuple[MemoryCaptureSink, io.StringIO]]:
    sink = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(LoggingRuntimeConfig(stream=stream, extra_sinks=[sink]))
    yield sink, stream


def _cipher() -> ChatCipher:
    return ChatCipher({1: bytes(range(32))}, 1)


def _string_values(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _string_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item)


def _assert_safe_deletion_events(sink: MemoryCaptureSink) -> None:
    for event in sink.events:
        if not event.event.startswith("deletion.propagation."):
            continue
        assert event.component == "deletion"
        assert event.trace == {}
        assert set(event.fields) == ALLOWED_FIELDS
        outcome = event.fields["outcome"]
        assert outcome in ALLOWED_OUTCOMES
        assert event.outcome == outcome
        assert event.reason == outcome
        assert event.fields["external_deletion_guaranteed"] is False
        count = event.fields["count"]
        assert isinstance(count, int) and not isinstance(count, bool)
        assert count >= 0
        if outcome == "failed":
            assert event.event == "deletion.propagation.failed"
        else:
            assert event.event == "deletion.propagation.finished"
        values = [event.event, event.message or "", event.reason or "", event.outcome]
        values.extend(_string_values(event.fields))
        for value_text in values:
            lowered = value_text.lower()
            for phrase in FORBIDDEN_CLAIMS:
                assert phrase not in lowered, f"forbidden deletion claim: {phrase}"


def _completed_stages(sink: MemoryCaptureSink) -> dict[str, object]:
    events = sink.find(event="deletion.propagation.finished")
    return {event.fields["stage"]: event for event in events}


def test_conversation_delete_emits_per_stage_events_and_retries_safely(
    postgres_dsn: str,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    asyncio.run(_exercise_conversation_delete(postgres_dsn, sink, stream))
    _assert_safe_deletion_events(sink)


async def _exercise_conversation_delete(
    dsn: str,
    sink: MemoryCaptureSink,
    stream: io.StringIO,
) -> None:
    cipher = _cipher()
    await apply_migrations(dsn, Path("migrations"), cipher=cipher)
    owner_id, persona_id, conversation_id, job_id, message_id = (
        uuid4() for _ in range(5)
    )
    secret_text = "SYNTHETIC_CONVERSATION_SECRET_274"
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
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
                insert(conversation).values(
                    id=conversation_id,
                    owner_id=owner_id,
                    persona_id=persona_id,
                    active=False,
                )
            )
            await session.execute(
                insert(chat_job).values(
                    id=job_id,
                    conversation_id=conversation_id,
                    input_sequence=1,
                    idempotency_key=uuid4(),
                    trace_id=uuid4(),
                    state="succeeded",
                    checkpoint="terminal",
                )
            )
            content_cipher, key_version = cipher.encrypt(secret_text, message_id.bytes)
            await session.execute(
                insert(message).values(
                    id=message_id,
                    conversation_id=conversation_id,
                    turn_id=job_id,
                    sequence=1,
                    role="user",
                    content_cipher=content_cipher,
                    key_version=key_version,
                )
            )
        chat = PostgresChat(sessions, cipher)
        async with sessions() as session, session.begin():
            await session.execute(
                text(
                    "ALTER TABLE outbox ADD CONSTRAINT outbox_test_conversation_check "
                    "CHECK (topic <> 'conversation.deleted')"
                )
            )
        with pytest.raises(ChatUnavailable):
            await chat.delete_conversation(owner_id, conversation_id, NOW, trace_id=uuid4())
        failed = sink.find(event="deletion.propagation.failed")
        assert len(failed) == 1
        assert any(
            event.fields["stage"] == "outbox" and event.fields["outcome"] == "failed"
            for event in failed
        )
        assert sink.find(event="deletion.propagation.finished") == []
        # The failed transaction rolled back the deletion effect.
        assert (await chat.conversation(owner_id, conversation_id)).id == conversation_id
        async with sessions() as session:
            assert (
                await session.scalar(
                    select(message.c.id).where(message.c.id == message_id)
                )
            ) == message_id
        async with sessions() as session, session.begin():
            await session.execute(
                text("ALTER TABLE outbox DROP CONSTRAINT outbox_test_conversation_check")
            )
        await chat.delete_conversation(owner_id, conversation_id, NOW, trace_id=uuid4())
        stages = _completed_stages(sink)
        expected_completed = {
            "memory_provenance",
            "outbox",
            "attachments",
            "messages",
            "captures",
            "tombstone",
        }
        assert expected_completed <= set(stages)
        for stage in expected_completed:
            assert stages[stage].fields["outcome"] == "completed"
        for stage in ("index_vector", "cache"):
            assert stages[stage].fields["outcome"] == "unsupported"
        assert stages["messages"].fields["count"] == 1
        with pytest.raises(ChatMissing):
            await chat.delete_conversation(owner_id, conversation_id, NOW)
        with pytest.raises(ChatMissing):
            await chat.conversation(owner_id, conversation_id)
        async with sessions() as session:
            assert (
                await session.scalar(
                    select(message.c.id).where(message.c.id == message_id)
                )
            ) is None
        serialized = json.dumps(sink.dicts, ensure_ascii=False) + stream.getvalue()
        for marker in (
            secret_text,
            str(owner_id),
            str(conversation_id),
            str(job_id),
            str(message_id),
        ):
            assert marker not in serialized
    finally:
        await engine.dispose()


def test_memory_delete_emits_per_stage_events_and_retries_safely(
    postgres_dsn: str,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    asyncio.run(_exercise_memory_delete(postgres_dsn, sink, stream))
    _assert_safe_deletion_events(sink)


async def _exercise_memory_delete(
    dsn: str,
    sink: MemoryCaptureSink,
    stream: io.StringIO,
) -> None:
    cipher = _cipher()
    await apply_migrations(dsn, Path("migrations"), cipher=cipher)
    owner_id = uuid4()
    secret_content = "SYNTHETIC_MEMORY_SECRET_274"
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresMemoryStore(sessions, cipher)
        memory_engine = MemoryEngine(store, clock=lambda: NOW)
        created = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content=secret_content,
                sources=(MemorySource(source_kind="manual"),),
            ),
            actor="user",
            now=NOW,
        )
        assert created.applied and created.memory is not None
        memory_id = created.memory.id
        version = created.memory.version
        async with sessions() as session, session.begin():
            await session.execute(
                text(
                    "ALTER TABLE outbox ADD CONSTRAINT outbox_test_memory_check "
                    "CHECK (topic <> 'memory.deleted')"
                )
            )
        with pytest.raises(MemoryUnavailable):
            await store.delete(owner_id, memory_id, version, now=NOW, trace_id=uuid4())
        failed = sink.find(event="deletion.propagation.failed")
        assert len(failed) == 1
        assert any(
            event.fields["stage"] == "outbox" and event.fields["outcome"] == "failed"
            for event in failed
        )
        assert sink.find(event="deletion.propagation.finished") == []
        still_active = await store.get(owner_id, memory_id)
        assert still_active is not None
        assert still_active.status == "active"
        assert still_active.content == secret_content
        async with sessions() as session, session.begin():
            await session.execute(
                text("ALTER TABLE outbox DROP CONSTRAINT outbox_test_memory_check")
            )
        await store.delete(owner_id, memory_id, version, now=NOW, trace_id=uuid4())
        stages = _completed_stages(sink)
        assert set(stages) == {"revisions", "provenance", "outbox", "tombstone", "captures"}
        for event in stages.values():
            assert event.fields["outcome"] == "completed"
        assert stages["revisions"].fields["count"] == 1
        assert stages["provenance"].fields["count"] >= 1
        assert stages["outbox"].fields["count"] == 1
        assert stages["tombstone"].fields["count"] == 1
        deleted = await store.get(owner_id, memory_id)
        assert deleted is not None
        assert deleted.status == "deleted"
        assert deleted.content == ""
        with pytest.raises(MemoryConflict):
            await store.delete(owner_id, memory_id, version, now=NOW)
        after_duplicate = await store.get(owner_id, memory_id)
        assert after_duplicate is not None
        assert after_duplicate.status == "deleted"
        assert after_duplicate.content == ""
        serialized = json.dumps(sink.dicts, ensure_ascii=False) + stream.getvalue()
        for marker in (secret_content, str(owner_id), str(memory_id)):
            assert marker not in serialized
    finally:
        await engine.dispose()


def test_knowledge_delete_emits_per_stage_events_and_retries_safely(
    postgres_dsn: str,
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    asyncio.run(_exercise_knowledge_delete(postgres_dsn, sink, stream))
    _assert_safe_deletion_events(sink)


async def _exercise_knowledge_delete(
    dsn: str,
    sink: MemoryCaptureSink,
    stream: io.StringIO,
) -> None:
    cipher = _cipher()
    await apply_migrations(dsn)
    owner_id = uuid4()
    secret_title = "SYNTHETIC_TITLE_274"
    secret_body = "SYNTHETIC_BODY_274"
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresKnowledgeStore(sessions, cipher)
        indexing = KnowledgeIndexingService(store, cipher, clock=lambda: NOW)
        document = await indexing.create_document(
            owner_id,
            KnowledgeDocumentInput(
                title=secret_title,
                body=secret_body,
                citation="SYNTHETIC_CITATION_274",
            ),
        )
        async with sessions() as session, session.begin():
            await session.execute(
                text(
                    "ALTER TABLE outbox ADD CONSTRAINT outbox_test_knowledge_check "
                    "CHECK (topic <> 'knowledge.deleted')"
                )
            )
        with pytest.raises(SQLAlchemyError):
            await store.delete_document(owner_id, document.id, document.version)
        failed = sink.find(event="deletion.propagation.failed")
        assert len(failed) == 1
        assert any(
            event.fields["stage"] == "outbox" and event.fields["outcome"] == "failed"
            for event in failed
        )
        assert sink.find(event="deletion.propagation.finished") == []
        still_active = await store.get_document(owner_id, document.id)
        assert still_active.status == "active"
        chunks = await store.list_chunks(owner_id, document.id)
        assert len(chunks) >= 1
        async with sessions() as session, session.begin():
            await session.execute(
                text("ALTER TABLE outbox DROP CONSTRAINT outbox_test_knowledge_check")
            )
        deleted = await store.delete_document(owner_id, document.id, document.version)
        finished = sink.find(event="deletion.propagation.finished")
        index_vector_events = [
            event for event in finished if event.fields["stage"] == "index_vector"
        ]
        assert len(index_vector_events) == 1
        assert index_vector_events[0].fields["outcome"] == "completed"
        assert index_vector_events[0].fields["count"] == len(chunks)
        cache_events = [
            event for event in finished if event.fields["stage"] == "cache"
        ]
        assert len(cache_events) == 1
        assert cache_events[0].fields["outcome"] == "unsupported"
        stages = _completed_stages(sink)
        assert "tombstone" in stages
        assert stages["tombstone"].fields["outcome"] == "completed"
        assert "outbox" in stages
        assert stages["outbox"].fields["outcome"] == "completed"
        assert "index_vector" in stages
        assert stages["index_vector"].fields["outcome"] == "completed"
        before_duplicate = len(finished)
        assert await store.delete_document(owner_id, document.id, document.version) == deleted
        assert len(sink.find(event="deletion.propagation.finished")) == before_duplicate
        async with sessions() as session:
            body = (
                await session.execute(
                    select(knowledge_document.c.body_ciphertext).where(
                        knowledge_document.c.id == document.id
                    )
                )
            ).scalar_one()
        assert body == b""
        serialized = json.dumps(sink.dicts, ensure_ascii=False) + stream.getvalue()
        for marker in (
            secret_title,
            secret_body,
            "SYNTHETIC_CITATION_274",
            str(owner_id),
            str(document.id),
        ):
            assert marker not in serialized
    finally:
        await engine.dispose()
