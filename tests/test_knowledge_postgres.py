from pathlib import Path

import pytest

from pda_persistence.migrations import _split_statements


def test_hybrid_schema_splits_into_complete_statements() -> None:
    path = Path("migrations/0017_knowledge_hybrid_search.sql")
    statements = _split_statements(path.read_text(encoding="utf-8"))
    assert statements[0] == "BEGIN"
    assert statements[-2:] == [
        "INSERT INTO schema_version (version) VALUES (17)",
        "COMMIT",
    ]
    sql = "\n".join(statements)
    for table in ("knowledge_fts_index", "search_vector"):
        for area in ("personal", "knowledge", "infrastructure", "external", "self"):
            assert f"PARTITION OF {table} FOR VALUES IN ('{area}')" in sql
    assert sql.count("WITH (security_barrier = true)") == 2
    assert "CHECK (area <> 'self' OR scope_kind = 'character')" in sql
    assert "CHECK (area <> 'infrastructure' OR scope_kind = 'owner_shared')" in sql
    assert "CHECK ((scope_kind = 'owner_shared') = (character_id IS NULL))" in sql
    assert any(
        statement.startswith("ALTER TABLE deletion_tombstone ADD CONSTRAINT")
        and all(
            f"'{entity}'" in statement
            for entity in (
                "memory",
                "conversation",
                "message",
                "character",
                "knowledge_document",
                "knowledge_chunk",
                "target",
            )
        )
        for statement in statements
    )


@pytest.mark.anyio
async def test_postgres_search_filters_before_ranking() -> None:
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime
    from typing import cast
    from uuid import uuid4

    import asyncpg

    from pda_memory.knowledge import KnowledgeStore, ScopedSearchGrant
    from pda_memory.tokenizer import KoreanAwareTokenizer
    from pda_persistence import PostgresKnowledgeStore
    from pda_persistence.settings import ChatCipher

    calls = []

    class Connection:
        async def fetch(self, sql, *args):
            calls.append((sql, args))
            return []

    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield Connection()

    owner_id, character_id, space_id = uuid4(), uuid4(), uuid4()
    as_of = datetime.now(UTC)
    grant = ScopedSearchGrant.for_context(
        owner_id, character_id, ("knowledge",), as_of=as_of
    )
    query = KoreanAwareTokenizer().parse_query("reference")
    store: KnowledgeStore = PostgresKnowledgeStore(
        cast(asyncpg.Pool, Pool()), ChatCipher({1: b"x" * 32}, 1)
    )
    assert await store.search_fts(grant, query, 5) == ()
    assert await store.search_vectors(grant, space_id, (1.0, 0.0), 2, 5) == ()

    assert len(calls) == 2
    for sql, args in calls:
        scope, ranking = sql.split(") SELECT", maxsplit=1)
        assert "MATERIALIZED" in scope
        assert "area = ANY" in scope
        for predicate in (
            "owner_id =",
            "scope_kind =",
            "character_id =",
            "status = 'active'",
            "deleted_at IS NULL",
            "expires_at >",
        ):
            assert predicate in scope
        assert args[:5] == (
            owner_id,
            ["knowledge"],
            "active_context",
            character_id,
            as_of,
        )
        assert "ORDER BY" in ranking
    assert "ts_rank_cd" in calls[0][0].split(") SELECT", maxsplit=1)[1]
    assert "space_id = $6" in calls[1][0].split(") SELECT", maxsplit=1)[0]
    assert calls[1][1][5] == space_id


def test_postgres_encrypted_knowledge_search_switch_and_delete() -> None:
    import asyncio
    import os

    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to a dedicated test service")
    asyncio.run(_exercise_postgres(dsn))


async def _exercise_postgres(dsn: str) -> None:
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    import asyncpg
    import httpx2

    from pda_memory.knowledge import (
        EmbeddingSpace,
        KnowledgeDocumentInput,
        KnowledgeIndexingService,
        ScopedSearchGrant,
        TargetInput,
    )
    from pda_memory.model import EmbeddingSpaceSwitchError
    from pda_memory.tokenizer import KoreanAwareTokenizer
    from pda_persistence import PostgresKnowledgeStore
    from pda_persistence.migrations import apply_migrations
    from pda_persistence.settings import ChatCipher

    database = f"pda_knowledge_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
        assert await apply_migrations(url, Path("migrations")) == list(range(1, 18))
        owner_id, other_owner, persona_id, character_id = (uuid4() for _ in range(4))
        now = datetime.now(UTC)
        async with asyncpg.create_pool(url, min_size=1, max_size=2) as pool:
            await pool.executemany(
                "INSERT INTO owner (id) VALUES ($1)", [(owner_id,), (other_owner,)]
            )
            await pool.execute(
                "INSERT INTO persona (id, owner_id, name, core_version) VALUES ($1,$2,'Main',1)",
                persona_id,
                owner_id,
            )
            await pool.execute(
                """INSERT INTO character_bundle (id, owner_id, persona_id, name, model_id, rig_path)
                   VALUES ($1,$2,$3,'Main','hanaka-haru','/models/hanaka-haru/rig.json')""",
                character_id,
                owner_id,
                persona_id,
            )
            cipher = ChatCipher({1: b"x" * 32}, 1)
            store = PostgresKnowledgeStore(pool, cipher)
            indexing = KnowledgeIndexingService(store, cipher, clock=lambda: now)
            doc = await indexing.create_document(
                owner_id,
                KnowledgeDocumentInput(
                    title="Reference",
                    body="Reference is recorded in this synthetic note.",
                    citation="Synthetic citation",
                ),
            )
            for metadata in (
                {"area": "external"},
                {
                    "area": "self",
                    "scope_kind": "character",
                    "character_id": character_id,
                },
                {"expires_at": now - timedelta(seconds=1)},
                {"status": "archived"},
            ):
                await indexing.create_document(
                    owner_id,
                    KnowledgeDocumentInput.model_validate(
                        {"title": "Reference", "body": "Reference", **metadata}
                    ),
                )
            await indexing.create_document(
                other_owner,
                KnowledgeDocumentInput(title="Reference", body="Reference"),
            )
            grant = ScopedSearchGrant.for_context(
                owner_id,
                character_id,
                ("knowledge",),
                as_of=now,
            )
            query = KoreanAwareTokenizer().parse_query("reference")
            assert [
                candidate.document_id
                for candidate in await store.search_fts(grant, query, 1)
            ] == [doc.id]
            (chunk,) = await store.list_chunks(owner_id, doc.id)
            terms = await store.get_scoped_terms(grant, chunk.id)
            assert terms is not None and "reference" in terms.title_lexemes
            raw = await pool.fetchrow(
                """SELECT d.title_ciphertext, d.body_ciphertext, d.citation_ciphertext, c.chunk_ciphertext
                   FROM knowledge_document d JOIN knowledge_chunk c ON c.document_id = d.id
                   WHERE d.id = $1""",
                doc.id,
            )
            assert raw is not None
            for field, plaintext in zip(
                raw.values(),
                (doc.title, doc.body, doc.citation, doc.body),
                strict=True,
            ):
                assert plaintext.encode() not in field
            plan = await pool.fetchval(
                """EXPLAIN (FORMAT JSON) SELECT chunk_id FROM v_active_fts_candidates
                   WHERE area = ANY(ARRAY['knowledge']::text[]) AND owner_id = $1
                     AND scope_kind = 'owner_shared' AND character_id IS NULL
                     AND (expires_at IS NULL OR expires_at > $2)""",
                owner_id,
                now,
            )
            assert "knowledge_fts_index_knowledge" in plan
            assert "knowledge_fts_index_external" not in plan

            async def build_space():
                return await store.create_embedding_space(
                    EmbeddingSpace(
                        id=uuid4(),
                        owner_id=owner_id,
                        provider_id="synthetic",
                        model="synthetic",
                        dimensions=2,
                        created_at=now,
                        updated_at=now,
                    )
                )

            first = await build_space()
            active_chunks = await store.list_active_chunks(owner_id, now)
            await store.upsert_vectors(
                owner_id,
                first.id,
                {
                    row.id: (0.5, 0.5) if owner_doc.id == doc.id else (1.0, 0.0)
                    for owner_doc, row in active_chunks
                },
            )
            assert (
                await store.switch_active_space_atomic(owner_id, first.id, now)
            ).state == "active"
            vector_hits = await store.search_vectors(grant, first.id, (1.0, 0.0), 2, 1)
            assert [hit.document_id for hit in vector_hits] == [doc.id]
            second = await build_space()
            with pytest.raises(EmbeddingSpaceSwitchError, match="pending"):
                await store.switch_active_space_atomic(owner_id, second.id, now)
            active = await store.get_active_space(owner_id)
            assert active is not None and active.id == first.id
            assert (
                await pool.fetchval(
                    "SELECT state FROM embedding_space WHERE id = $1", first.id
                )
                == "active"
            )
            await store.upsert_vectors(
                owner_id,
                second.id,
                {row.id: (1.0, 0.0) for _, row in active_chunks},
            )
            assert (
                await store.switch_active_space_atomic(owner_id, second.id, now)
            ).id == second.id
            assert (
                await pool.fetchval(
                    "SELECT state FROM embedding_space WHERE id = $1", first.id
                )
                == "retired"
            )
            assert await store.search_vectors(grant, first.id, (1.0, 0.0), 2, 1) == ()

            target = await store.create_target(
                owner_id,
                TargetInput(
                    kind="host",
                    name="test-host",
                    description="Private target notes",
                ),
            )
            assert b"Private target notes" not in await pool.fetchval(
                "SELECT notes_ciphertext FROM target WHERE id = $1",
                target.id,
            )
            infra = await indexing.create_document(
                owner_id,
                KnowledgeDocumentInput(
                    title="Test infrastructure",
                    body="Test inventory note",
                    area="infrastructure",
                    target_ids=(target.id,),
                ),
            )
            assert (
                await store.delete_target(owner_id, target.id)
            ).entity_type == "target"
            assert (await store.get_document(owner_id, infra.id)).target_ids == ()
            assert (
                await pool.fetchval(
                    "SELECT notes_ciphertext FROM target WHERE id = $1", target.id
                )
                is None
            )

            # An outbox constraint failure must roll back the ciphertext wipe and index removal.
            await pool.execute(
                "ALTER TABLE outbox ADD CONSTRAINT outbox_test_knowledge_check CHECK (topic <> 'knowledge.deleted')"
            )
            with pytest.raises(asyncpg.CheckViolationError):
                await store.delete_document(owner_id, doc.id, doc.version)
            assert await store.list_chunks(owner_id, doc.id) == (chunk,)
            assert await store.search_fts(grant, query, 1)
            await pool.execute(
                "ALTER TABLE outbox DROP CONSTRAINT outbox_test_knowledge_check"
            )
            deleted = await store.delete_document(owner_id, doc.id, doc.version)
            assert await store.delete_document(owner_id, doc.id, doc.version) == deleted
            assert await store.search_fts(grant, query, 1) == ()
            assert await store.search_vectors(grant, second.id, (1.0, 0.0), 2, 1) == ()
            for table in (
                "search_vector",
                "knowledge_fts_index",
                "knowledge_chunk",
            ):
                assert not await pool.fetchval(
                    f"SELECT EXISTS (SELECT FROM {table} WHERE document_id = $1)",
                    doc.id,
                )
            assert (
                await pool.fetchval(
                    "SELECT body_ciphertext FROM knowledge_document WHERE id = $1",
                    doc.id,
                )
                == b""
            )
            ids = [doc.id, chunk.id, target.id]
            assert (
                await pool.fetchval(
                    "SELECT count(*) FROM deletion_tombstone WHERE entity_id = ANY($1::uuid[])",
                    ids,
                )
                == 3
            )
            outbox = await pool.fetch(
                "SELECT topic, entity_type FROM outbox WHERE entity_id = ANY($1::uuid[])",
                ids,
            )
            assert sorted(tuple(row) for row in outbox) == [
                ("knowledge.deleted", "knowledge_chunk"),
                ("knowledge.deleted", "knowledge_document"),
                ("target.deleted", "target"),
            ]
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.close()
