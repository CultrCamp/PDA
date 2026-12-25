"""Knowledge hybrid search on the Alembic-built schema (ADR-023)."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from pda_memory.knowledge import (
    EmbeddingSpace,
    KnowledgeConflictLink,
    KnowledgeDocumentInput,
    KnowledgeIndexingService,
    ScopedSearchGrant,
    TargetInput,
)
from pda_memory.model import EmbeddingSpaceSwitchError
from pda_memory.tokenizer import KoreanAwareTokenizer
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import (
    create_engine,
    create_sessionmaker,
    is_check_violation,
)
from pda_persistence.knowledge_store import PostgresKnowledgeStore
from pda_persistence.schema import (
    character_bundle,
    deletion_tombstone,
    embedding_space,
    knowledge_chunk,
    knowledge_document,
    outbox,
    owner,
    persona,
)
from pda_persistence.settings import ChatCipher


def test_hybrid_schema_declares_partitions_views_and_checks() -> None:
    from pda_persistence.schema import metadata

    for name in ("knowledge_fts_index", "search_vector"):
        table = metadata.tables[name]
        assert table.kwargs["postgresql_partition_by"] == "LIST (area)"
    assert metadata.tables["v_active_fts_candidates"].info["view"] is True
    assert metadata.tables["v_active_vector_candidates"].info["view"] is True
    checks = {
        constraint.name
        for constraint in metadata.tables["knowledge_document"].constraints
    }
    assert "knowledge_document_scope_kind_check" in checks


def test_postgres_search_filters_before_ranking(postgres_dsn: str) -> None:
    asyncio.run(_exercise_filters(postgres_dsn))


async def _exercise_filters(dsn: str) -> None:
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        owner_id, other_owner, persona_id, character_id = (uuid4() for _ in range(4))
        now = datetime.now(UTC)
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(persona).values(
                    id=persona_id, owner_id=owner_id, name="Main", core_version=1
                )
            )
            await session.execute(
                insert(character_bundle).values(
                    id=character_id,
                    owner_id=owner_id,
                    persona_id=persona_id,
                    name="Main",
                    model_id="hanaka-haru",
                    rig_path="/models/hanaka-haru/rig.json",
                )
            )
        cipher = ChatCipher({1: b"x" * 32}, 1)
        store = PostgresKnowledgeStore(sessions, cipher)
        indexing = KnowledgeIndexingService(store, cipher, clock=lambda: now)
        allowed = await indexing.create_document(
            owner_id,
            KnowledgeDocumentInput(
                title="Reference",
                body="Reference is recorded in this synthetic note.",
                citation="Synthetic citation",
            ),
        )
        for metadata in (
            {"area": "external"},
            {"area": "self", "scope_kind": "character", "character_id": character_id},
            {"expires_at": now - timedelta(seconds=1)},
            {"status": "archived"},
        ):
            await indexing.create_document(
                owner_id,
                KnowledgeDocumentInput.model_validate(
                    {"title": "Reference", "body": "Reference", **metadata}
                ),
            )
        grant = ScopedSearchGrant.for_context(
            owner_id, character_id, ("knowledge",), as_of=now
        )
        other_grant = ScopedSearchGrant.for_context(
            other_owner, character_id, ("knowledge",), as_of=now
        )
        query = KoreanAwareTokenizer().parse_query("reference")
        assert [
            candidate.document_id
            for candidate in await store.search_fts(grant, query, 10)
        ] == [allowed.id]
        assert await store.search_fts(other_grant, query, 10) == ()
        assert await store.search_fts(grant, query, 0) == ()
        # Vectors also filter by scope before ranking.
        space = await store.create_embedding_space(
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
        active_chunks = await store.list_active_chunks(owner_id, now)
        await store.upsert_vectors(
            owner_id,
            space.id,
            {row.id: (1.0, 0.0) for _, row in active_chunks},
        )
        await store.switch_active_space_atomic(owner_id, space.id, now)
        assert (
            await store.search_vectors(other_grant, space.id, (1.0, 0.0), 2, 10) == ()
        )
        hits = await store.search_vectors(grant, space.id, (1.0, 0.0), 2, 10)
        assert [hit.document_id for hit in hits] == [allowed.id]

        forbidden = await indexing.create_document(
            owner_id, KnowledgeDocumentInput(title="Reference", body="Reference")
        )
        chunks = await store.list_chunks(owner_id, forbidden.id)
        allowed_chunks = await store.list_chunks(owner_id, allowed.id)
        space = await store.create_embedding_space(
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
        await store.upsert_vectors(
            owner_id,
            space.id,
            {
                chunk.id: ((1.0, 0.0) if doc.id == forbidden.id else (0.0, 1.0))
                for doc, chunk in await store.list_active_chunks(owner_id, now)
            },
        )
        await store.switch_active_space_atomic(owner_id, space.id, now)
        await store.upsert_conflict_link(
            KnowledgeConflictLink(
                owner_id=owner_id,
                from_document_id=allowed.id,
                to_document_id=forbidden.id,
                kind="contradicts",
                note="Private conflict",
            )
        )
        unrestricted = await store.search_vectors(grant, space.id, (1.0, 0.0), 2, 1)
        assert unrestricted[0].document_id == forbidden.id
        restricted = ScopedSearchGrant.for_context(
            owner_id,
            character_id,
            ("knowledge",),
            as_of=now,
            allowed_document_ids=(allowed.id,),
        )
        assert [
            hit.document_id for hit in await store.search_fts(restricted, query, 1)
        ] == [allowed.id]
        vector_hits = await store.search_vectors(restricted, space.id, (1.0, 0.0), 2, 1)
        assert [hit.document_id for hit in vector_hits] == [allowed.id]
        assert vector_hits[0].vector_rank == 1
        assert await store.get_scoped_chunk(restricted, chunks[0].id) is None
        assert await store.get_scoped_terms(restricted, chunks[0].id) is None
        assert (
            await store.list_conflicts_for_documents(
                restricted, (allowed.id, forbidden.id)
            )
            == ()
        )
        assert [doc.id for doc in await store.list_documents(restricted)] == [
            allowed.id
        ]
        assert [
            doc.id
            for doc in await store.list_documents(restricted, include_expired=True)
        ] == [allowed.id]
        empty = ScopedSearchGrant.for_context(owner_id, allowed_document_ids=())
        assert await store.search_fts(empty, query, 1) == ()
        assert await store.search_vectors(empty, space.id, (1.0, 0.0), 2, 1) == ()
        assert await store.get_scoped_chunk(empty, allowed_chunks[0].id) is None
        target = await store.create_target(
            owner_id, TargetInput(kind="host", name="Synthetic restricted host")
        )
        infrastructure = await indexing.create_document(
            owner_id,
            KnowledgeDocumentInput(
                title="Reference",
                body="Restricted inventory",
                area="infrastructure",
                target_ids=(target.id,),
            ),
        )
        all_owned = ScopedSearchGrant.for_context(owner_id, character_id)
        assert (await store.get_targets_for_documents(all_owned, (infrastructure.id,)))[
            infrastructure.id
        ][0].id == target.id
        assert await store.get_targets_for_documents(empty, (infrastructure.id,)) == {}
    finally:
        await engine.dispose()


def test_postgres_encrypted_knowledge_search_switch_and_delete(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_encrypted(postgres_dsn))


async def _exercise_encrypted(dsn: str) -> None:
    url = dsn
    assert await apply_migrations(url) != []
    owner_id, other_owner, persona_id, character_id = (uuid4() for _ in range(4))
    now = datetime.now(UTC)
    engine = create_engine(url, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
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
                insert(character_bundle).values(
                    id=character_id,
                    owner_id=owner_id,
                    persona_id=persona_id,
                    name="Main",
                    model_id="hanaka-haru",
                    rig_path="/models/hanaka-haru/rig.json",
                )
            )
        cipher = ChatCipher({1: b"x" * 32}, 1)
        store = PostgresKnowledgeStore(sessions, cipher)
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
            {"area": "self", "scope_kind": "character", "character_id": character_id},
            {"expires_at": now - timedelta(seconds=1)},
            {"status": "archived"},
        ):
            await indexing.create_document(
                owner_id,
                KnowledgeDocumentInput.model_validate(
                    {"title": "Reference", "body": "Reference", **metadata}
                ),
            )
        other_grant = ScopedSearchGrant.for_context(
            other_owner, character_id, ("knowledge",), as_of=now
        )
        grant = ScopedSearchGrant.for_context(
            owner_id, character_id, ("knowledge",), as_of=now
        )
        query = KoreanAwareTokenizer().parse_query("reference")
        assert await store.search_fts(other_grant, query, 1) == ()
        assert [
            candidate.document_id
            for candidate in await store.search_fts(grant, query, 1)
        ] == [doc.id]
        (chunk,) = await store.list_chunks(owner_id, doc.id)
        terms = await store.get_scoped_terms(grant, chunk.id)
        assert terms is not None and "reference" in terms.title_lexemes
        async with sessions() as session:
            raw = (
                (
                    await session.execute(
                        select(
                            knowledge_document.c.title_ciphertext,
                            knowledge_document.c.body_ciphertext,
                            knowledge_document.c.citation_ciphertext,
                            knowledge_chunk.c.chunk_ciphertext,
                        )
                        .select_from(knowledge_document)
                        .join(
                            knowledge_chunk,
                            knowledge_chunk.c.document_id == knowledge_document.c.id,
                        )
                        .where(knowledge_document.c.id == doc.id)
                    )
                )
                .mappings()
                .first()
            )
        assert raw is not None
        for field, plaintext in zip(
            (
                raw["title_ciphertext"],
                raw["body_ciphertext"],
                raw["citation_ciphertext"],
                raw["chunk_ciphertext"],
            ),
            (doc.title, doc.body, doc.citation, doc.body),
            strict=True,
        ):
            assert plaintext.encode() not in bytes(field)
        async with sessions() as session:
            plan = (
                await session.execute(
                    text(
                        """EXPLAIN (FORMAT JSON) SELECT chunk_id FROM v_active_fts_candidates
                           WHERE area = ANY(ARRAY['knowledge']::text[]) AND owner_id = :owner
                             AND scope_kind = 'owner_shared' AND character_id IS NULL
                             AND (expires_at IS NULL OR expires_at > :now)"""
                    ).bindparams(owner=owner_id, now=now)
                )
            ).scalar_one()
        assert "knowledge_fts_index_knowledge" in str(plan)
        assert "knowledge_fts_index_external" not in str(plan)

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
        assert await store.search_vectors(other_grant, first.id, (1.0, 0.0), 2, 1) == ()
        vector_hits = await store.search_vectors(grant, first.id, (1.0, 0.0), 2, 1)
        assert [hit.document_id for hit in vector_hits] == [doc.id]
        second = await build_space()
        with pytest.raises(EmbeddingSpaceSwitchError, match="pending"):
            await store.switch_active_space_atomic(owner_id, second.id, now)
        active = await store.get_active_space(owner_id)
        assert active is not None and active.id == first.id
        async with sessions() as session:
            state = (
                await session.execute(
                    select(embedding_space.c.state).where(
                        embedding_space.c.id == first.id
                    )
                )
            ).scalar_one()
        assert state == "active"
        await store.upsert_vectors(
            owner_id,
            second.id,
            {row.id: (1.0, 0.0) for _, row in active_chunks},
        )
        assert (
            await store.switch_active_space_atomic(owner_id, second.id, now)
        ).id == second.id
        async with sessions() as session:
            state = (
                await session.execute(
                    select(embedding_space.c.state).where(
                        embedding_space.c.id == first.id
                    )
                )
            ).scalar_one()
        assert state == "retired"
        assert await store.search_vectors(grant, first.id, (1.0, 0.0), 2, 1) == ()

        target = await store.create_target(
            owner_id,
            TargetInput(
                kind="host",
                name="test-host",
                description="Private target notes",
            ),
        )
        async with sessions() as session:
            notes = (
                await session.execute(
                    text(
                        "SELECT notes_ciphertext FROM target WHERE id = :id"
                    ).bindparams(id=target.id)
                )
            ).scalar_one()
        assert b"Private target notes" not in notes
        infra = await indexing.create_document(
            owner_id,
            KnowledgeDocumentInput(
                title="Test infrastructure",
                body="Test inventory note",
                area="infrastructure",
                target_ids=(target.id,),
            ),
        )
        assert (await store.delete_target(owner_id, target.id)).entity_type == "target"
        assert (await store.get_document(owner_id, infra.id)).target_ids == ()
        async with sessions() as session:
            notes = (
                await session.execute(
                    text(
                        "SELECT notes_ciphertext FROM target WHERE id = :id"
                    ).bindparams(id=target.id)
                )
            ).scalar_one()
        assert notes is None

        # An outbox constraint failure must roll back the ciphertext wipe and index removal.
        async with sessions() as session, session.begin():
            await session.execute(
                text(
                    "ALTER TABLE outbox ADD CONSTRAINT outbox_test_knowledge_check "
                    "CHECK (topic <> 'knowledge.deleted')"
                )
            )
        with pytest.raises(SQLAlchemyError) as rejected:
            await store.delete_document(owner_id, doc.id, doc.version)
        assert is_check_violation(rejected.value)
        assert await store.list_chunks(owner_id, doc.id) == (chunk,)
        assert await store.search_fts(grant, query, 1)
        async with sessions() as session, session.begin():
            await session.execute(
                text("ALTER TABLE outbox DROP CONSTRAINT outbox_test_knowledge_check")
            )
        deleted = await store.delete_document(owner_id, doc.id, doc.version)
        assert await store.delete_document(owner_id, doc.id, doc.version) == deleted
        assert await store.search_fts(grant, query, 1) == ()
        assert await store.search_vectors(grant, second.id, (1.0, 0.0), 2, 1) == ()
        async with sessions() as session:
            for table in (
                "search_vector",
                "knowledge_fts_index",
                "knowledge_chunk",
            ):
                exists = (
                    await session.execute(
                        text(
                            f"SELECT EXISTS (SELECT FROM {table} WHERE document_id = :id)"
                        ).bindparams(id=doc.id)
                    )
                ).scalar_one()
                assert not exists
            body = (
                await session.execute(
                    select(knowledge_document.c.body_ciphertext).where(
                        knowledge_document.c.id == doc.id
                    )
                )
            ).scalar_one()
        assert body == b""
        ids = [doc.id, chunk.id, target.id]
        async with sessions() as session:
            tombstones = (
                (
                    await session.execute(
                        select(deletion_tombstone.c.entity_id).where(
                            deletion_tombstone.c.entity_id.in_(ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            outbox_rows = (
                await session.execute(
                    select(outbox.c.topic, outbox.c.entity_type).where(
                        outbox.c.entity_id.in_(ids)
                    )
                )
            ).all()
        assert len(tombstones) == 3
        assert sorted(tuple(row) for row in outbox_rows) == [
            ("knowledge.deleted", "knowledge_chunk"),
            ("knowledge.deleted", "knowledge_document"),
            ("target.deleted", "target"),
        ]
    finally:
        await engine.dispose()
