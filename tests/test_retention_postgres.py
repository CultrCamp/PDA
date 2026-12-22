import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx2
import pytest

from pda_memory import MemoryEngine, MemoryProposal, MemorySource
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.memory import PostgresMemoryStore
from pda_persistence.migrations import apply_migrations
from pda_persistence.postgres import PostgresChat
from pda_persistence.retention import PostgresRetentionStore
from pda_persistence.routing import RoutingChat
from pda_persistence.settings import ChatCipher


def test_postgres_retention_cleanup_archive_delete_and_ephemeral() -> None:
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to a dedicated test service")
    asyncio.run(exercise(dsn))


async def exercise(dsn: str) -> None:
    database = f"pda_retention_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
        assert await apply_migrations(url, Path("migrations")) == list(range(1, 17))
        owner_id, persona_id = uuid4(), uuid4()
        now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        cipher = ChatCipher({1: bytes(range(32))}, 1)
        async with asyncpg.create_pool(url, min_size=1, max_size=4) as pool:
            await pool.execute("INSERT INTO owner (id) VALUES ($1)", owner_id)
            await pool.execute(
                "INSERT INTO persona (id, owner_id, name, core_version) VALUES ($1,$2,'Main',1)",
                persona_id,
                owner_id,
            )
            await pool.execute(
                "INSERT INTO persona_traits (persona_id, tone) VALUES ($1,'concise')",
                persona_id,
            )
            await pool.execute(
                "INSERT INTO conversation (id, owner_id, persona_id) VALUES ($1,$2,$3)",
                uuid4(),
                owner_id,
                persona_id,
            )
            chat = PostgresChat(pool, cipher)
            retention = PostgresRetentionStore(pool)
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
            assert await chat.recalculate_expiry(owner_id, 7, now) == 2
            messages = await chat.messages(owner_id, 0, 10)
            expires_at = messages[0].expires_at
            assert expires_at is not None
            assert abs(
                (expires_at - messages[0].created_at) - timedelta(days=7)
            ) < timedelta(seconds=10)

            memory_engine = MemoryEngine(PostgresMemoryStore(pool), clock=lambda: now)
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
            async with pool.acquire() as connection:
                stale = await connection.fetchrow(
                    "SELECT status, active FROM conversation WHERE id=$1",
                    turn.conversation_id,
                )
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
            async with pool.acquire() as connection:
                tombstone = await connection.fetchrow(
                    """SELECT propagation_state FROM deletion_tombstone
                       WHERE entity_type='memory' AND entity_id=$1""",
                    memory_id,
                )
                assert tombstone["propagation_state"] == "propagated"
                event = await connection.fetchrow(
                    "SELECT topic FROM outbox WHERE entity_id=$1", memory_id
                )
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
            async with pool.acquire() as connection:
                tombstone = await connection.fetchrow(
                    """SELECT propagation_state FROM deletion_tombstone
                       WHERE entity_type='conversation' AND entity_id=$1""",
                    new_active.id,
                )
                assert tombstone["propagation_state"] == "propagated"
                event = await connection.fetchrow(
                    "SELECT topic FROM outbox WHERE entity_id=$1", new_active.id
                )
                assert event["topic"] == "conversation.deleted"

            # Temporary turns route through memory and never insert durable rows.
            routing = RoutingChat(pool, cipher, EphemeralConversationStore())
            conversations_before = await pool.fetchval(
                "SELECT count(*) FROM conversation"
            )
            messages_before = await pool.fetchval("SELECT count(*) FROM message")
            status = await routing.ephemeral_start(owner_id)
            assert status.active is True
            temp_turn = await routing.submit(
                owner_id, uuid4(), "temporary text", uuid4()
            )
            temp_claim = await routing.claim(owner_id, uuid4())
            assert temp_claim is not None and temp_claim.ephemeral is True
            assert temp_claim.turn.id == temp_turn.id
            await routing.finish(temp_claim, "chat.completed", reply="temporary reply")
            assert (
                await pool.fetchval("SELECT count(*) FROM conversation")
                == conversations_before
            )
            assert (
                await pool.fetchval("SELECT count(*) FROM message") == messages_before
            )
            assert (await routing.active(owner_id)).ephemeral is True
            assert [m.text for m in await routing.messages(owner_id, 0, 10)] == [
                "temporary text",
                "temporary reply",
            ]

            stopped = await routing.ephemeral_stop(owner_id)
            assert stopped.active is False
            assert (await routing.active(owner_id)).id == replacement.id
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.close()
