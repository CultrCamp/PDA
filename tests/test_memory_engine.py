from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from pda_memory import (
    MEMORY_LAYERS,
    MEMORY_TYPES,
    InMemoryMemoryStore,
    MemoryConflict,
    MemoryEngine,
    MemoryMissing,
    MemoryProposal,
    MemoryQuery,
    MemoryRole,
    MemorySource,
    MemoryTurnContext,
)

_CHARACTER_ID = uuid4()
_CONVERSATION_ID = uuid4()
_TURN_ID = uuid4()


def _source(character_id=_CHARACTER_ID) -> tuple[MemorySource, ...]:
    return (
        MemorySource(
            source_kind="conversation",
            source_character_id=character_id,
            conversation_id=_CONVERSATION_ID,
            turn_id=_TURN_ID,
            source_time=datetime(2026, 12, 22, tzinfo=UTC),
            citation_label="synthetic",
        ),
    )


def _proposal(**overrides) -> MemoryProposal:
    base: dict[str, Any] = {
        "op": "create",
        "type": "semantic",
        "area": "personal",
        "layer": "long_term",
        "scope_kind": "owner_shared",
        "origin_character_id": _CHARACTER_ID,
        "content": "User prefers synthetic tea.",
        "sources": _source(),
        "fact_kind": "explicit",
        "confidence": 0.9,
        "importance": 0.6,
        "reason": "synthetic",
    }
    base.update(overrides)
    return MemoryProposal(**base)


def test_automatic_memory_cannot_target_another_character() -> None:
    import asyncio

    async def run() -> None:
        owner_id, character_a, character_b = uuid4(), uuid4(), uuid4()
        engine = MemoryEngine(InMemoryMemoryStore())
        proposal = _proposal(
            scope_kind="character",
            character_id=character_b,
            origin_character_id=character_a,
            type="episodic",
        )
        outcome = await engine.apply(
            owner_id, proposal, actor="memory_role", origin_character_id=character_a
        )
        assert outcome.applied is False
        assert (
            await engine.search(
                owner_id, MemoryQuery(), allowed_character_id=character_b
            )
            == []
        )

    asyncio.run(run())


@pytest.mark.parametrize("mismatch", ["character", "conversation", "turn", "missing"])
def test_automatic_memory_requires_trusted_conversation_provenance(
    mismatch: str,
) -> None:
    import asyncio

    async def run() -> None:
        owner_id, character_id, conversation_id, turn_id = (
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )
        engine = MemoryEngine(InMemoryMemoryStore())
        source = MemorySource(
            source_kind="conversation",
            source_character_id=uuid4() if mismatch == "character" else character_id,
            conversation_id=uuid4() if mismatch == "conversation" else conversation_id,
            turn_id=uuid4() if mismatch == "turn" else turn_id,
        )
        proposal = _proposal(origin_character_id=character_id, sources=(source,))
        outcome = await engine.apply(
            owner_id,
            proposal,
            actor="memory_role",
            origin_character_id=None if mismatch == "missing" else character_id,
            origin_conversation_id=conversation_id,
            origin_turn_id=turn_id,
        )
        assert outcome.applied is False
        assert (
            await engine.search(
                owner_id, MemoryQuery(), allowed_character_id=character_id
            )
            == []
        )

    asyncio.run(run())


@pytest.mark.parametrize(
    "operation", ["update", "merge", "contradict", "delete", "pin"]
)
@pytest.mark.parametrize("mismatch", ["character", "scope", "area", "type"])
def test_existing_memory_id_cannot_override_proposal_scope(
    operation: str, mismatch: str
) -> None:
    import asyncio

    async def run() -> None:
        owner_id, character_a, character_b = uuid4(), uuid4(), uuid4()
        engine = MemoryEngine(InMemoryMemoryStore())
        proposal = _proposal(scope_kind="character", character_id=character_b)
        created = await engine.apply(owner_id, proposal, actor="user")
        assert created.memory is not None
        changes = {
            "character": {"character_id": character_a},
            "scope": {"scope_kind": "owner_shared", "character_id": None},
            "area": {"area": "knowledge"},
            "type": {"type": "procedural"},
        }[mismatch]
        forged = proposal.model_copy(
            update={
                "op": operation,
                "existing_id": created.memory.id,
                "expected_version": 1,
                "content": "forged mutation",
                **changes,
            }
        )
        with pytest.raises(MemoryMissing):
            await engine.apply(owner_id, forged, actor="user")
        assert await engine.get(owner_id, created.memory.id) == created.memory
        assert len(await engine.history(owner_id, created.memory.id)) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "memory_type", ["short_term", "episodic", "relational", "self"]
)
def test_experience_memories_cannot_be_owner_shared(memory_type: str) -> None:
    import asyncio

    async def run() -> None:
        owner_id = uuid4()
        engine = MemoryEngine(InMemoryMemoryStore())
        rejected = await engine.apply(
            owner_id, _proposal(type=memory_type), actor="user"
        )
        assert rejected.reason == "character_memory_required"
        assert (
            await engine.search(owner_id, MemoryQuery(), allowed_character_id=None)
            == []
        )

    asyncio.run(run())


@pytest.mark.parametrize("op", ["update", "merge", "pin", "delete"])
def test_existing_shared_short_term_memory_remains_manageable(op) -> None:
    import asyncio

    from pda_memory.model import MemoryRecord, MemoryRevision

    async def run() -> None:
        owner_id = uuid4()
        now = datetime(2026, 12, 25, tzinfo=UTC)
        store = InMemoryMemoryStore()
        engine = MemoryEngine(store, clock=lambda: now)
        memory_id, revision_id = uuid4(), uuid4()
        record = MemoryRecord(
            id=memory_id,
            owner_id=owner_id,
            scope_kind="owner_shared",
            area="personal",
            type="short_term",
            layer="recent",
            content="Existing declared shared record",
            fact_kind="explicit",
            confidence=0.8,
            importance=0.5,
            status="active",
            version=1,
            current_revision_id=revision_id,
            created_at=now,
            updated_at=now,
        )
        revision = MemoryRevision(
            id=revision_id,
            memory_id=memory_id,
            content=record.content,
            fact_kind=record.fact_kind,
            confidence=record.confidence,
            actor="user",
            created_at=now,
        )
        await store.create(owner_id, record, revision, now=now)
        outcome = await engine.apply(
            owner_id,
            _proposal(
                op=op,
                type="short_term",
                existing_id=memory_id,
                expected_version=1,
                pinned=True,
            ),
            actor="user",
        )
        assert outcome.applied
        assert outcome.memory is not None
        assert outcome.memory.scope_kind == "owner_shared"
        assert outcome.memory.character_id is None
        if op == "delete":
            assert outcome.memory.status == "deleted"
            assert (await engine.export(owner_id)).tombstones[0].entity_id == memory_id

    asyncio.run(run())


@pytest.mark.parametrize("scope_kind", ["owner_shared", "character"])
def test_temporary_memory_skips_both_scopes_before_origin_validation(
    scope_kind: str,
) -> None:
    import asyncio

    async def run() -> None:
        owner_id, character_id = uuid4(), uuid4()
        engine = MemoryEngine(InMemoryMemoryStore())
        outcome = await engine.apply(
            owner_id,
            _proposal(
                scope_kind=scope_kind,
                character_id=character_id if scope_kind == "character" else None,
            ),
            actor="memory_role",
            temporary=True,
        )
        assert outcome.reason == "temporary_conversation"
        assert (
            await engine.search(
                owner_id, MemoryQuery(), allowed_character_id=character_id
            )
            == []
        )

    asyncio.run(run())


def test_automatic_extraction_preserves_each_characters_experiences() -> None:
    import asyncio

    async def run() -> None:
        owner_id, character_a, character_b = uuid4(), uuid4(), uuid4()
        engine = MemoryEngine(InMemoryMemoryStore())
        for character_id, user_text in (
            (character_a, "Yesterday we visited the library."),
            (character_b, "Yesterday we visited the park."),
        ):
            context = MemoryTurnContext(
                character_id=character_id,
                conversation_id=uuid4(),
                turn_id=uuid4(),
                user_text=user_text,
            )
            proposals = MemoryRole().propose(context)
            assert len(proposals) == 1
            outcome = await engine.apply(
                owner_id,
                proposals[0],
                actor="memory_role",
                origin_character_id=context.character_id,
                origin_conversation_id=context.conversation_id,
                origin_turn_id=context.turn_id,
            )
            assert outcome.applied is True
        visible_a = await engine.search(
            owner_id, MemoryQuery(), allowed_character_id=character_a
        )
        visible_b = await engine.search(
            owner_id, MemoryQuery(), allowed_character_id=character_b
        )
        assert [item.content for item in visible_a] == [
            "Yesterday we visited the library."
        ]
        assert [item.content for item in visible_b] == [
            "Yesterday we visited the park."
        ]

    asyncio.run(run())


def test_memory_layers_types_and_provenance_round_trip() -> None:
    owner_id = uuid4()
    character_id = uuid4()
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    store = InMemoryMemoryStore()
    engine = MemoryEngine(store, clock=lambda: now)

    assert len(MEMORY_LAYERS) == 5
    assert len(MEMORY_TYPES) == 6

    async def run() -> None:
        for layer in MEMORY_LAYERS:
            outcome = await engine.apply(
                owner_id,
                _proposal(
                    layer=layer,
                    content=f"fact in {layer}",
                    fact_kind="explicit",
                ),
                actor="user",
            )
            assert outcome.applied is True
            assert outcome.memory is not None
            assert outcome.memory.layer == layer
            assert outcome.memory.sources[0].source_kind == "conversation"
            assert outcome.memory.sources[0].source_time is not None
            assert outcome.memory.importance == pytest.approx(0.6)
            assert outcome.memory.confidence == pytest.approx(0.9)

        episodic = await engine.apply(
            owner_id,
            _proposal(
                type="episodic",
                area="personal",
                scope_kind="character",
                character_id=character_id,
                origin_character_id=character_id,
                sources=_source(character_id),
                content="We visited the synthetic library yesterday.",
                fact_kind="verified_external",
            ),
            actor="memory_role",
            origin_character_id=character_id,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert episodic.applied is True
        assert episodic.memory is not None
        assert episodic.memory.type == "episodic"
        assert episodic.memory.fact_kind == "verified_external"

        # Character scope is isolated from another character and from shared-only search.
        shared = await engine.search(
            owner_id,
            MemoryQuery(query="fact in long_term", limit=20),
            allowed_character_id=uuid4(),
        )
        assert len(shared) == 1
        other_character = await engine.search(
            owner_id,
            MemoryQuery(limit=50),
            allowed_character_id=uuid4(),
        )
        assert all(item.type != "episodic" for item in other_character)
        visible = await engine.search(
            owner_id,
            MemoryQuery(types=("episodic",), limit=50),
            allowed_character_id=character_id,
        )
        assert [item.content for item in visible] == [
            "We visited the synthetic library yesterday."
        ]

    import asyncio

    asyncio.run(run())


def test_scope_invariants_validation_and_low_confidence() -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryMemoryStore()
    engine = MemoryEngine(store, clock=lambda: now)

    async def run() -> None:
        invalid = await engine.apply(
            owner_id,
            _proposal(
                scope_kind="owner_shared",
                type="episodic",
                content="shared episodic is not allowed",
            ),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert invalid.applied is False
        assert invalid.reason == "character_memory_required"

        missing_character = await engine.apply(
            owner_id,
            _proposal(scope_kind="character", character_id=None, type="semantic"),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert missing_character.reason == "character_id_required"

        low_skip = await engine.apply(
            owner_id,
            _proposal(content="very weak", confidence=0.2),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert low_skip.applied is False
        assert low_skip.reason == "low_confidence_skip"

        review = await engine.apply(
            owner_id,
            _proposal(content="needs review", confidence=0.45, fact_kind="inferred"),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert review.applied is True
        assert review.memory is not None
        assert review.memory.status == "pending_review"
        assert review.memory.fact_kind == "inferred"

        temporary = await engine.apply(
            owner_id,
            _proposal(content="temporary"),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
            temporary=True,
        )
        assert temporary.applied is False
        assert temporary.reason == "temporary_conversation"

        # Automatic roles cannot create or mutate core memories, and inference cannot be promoted.
        auto_core = await engine.apply(
            owner_id,
            _proposal(layer="core", content="auto core"),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert auto_core.applied is False
        assert auto_core.reason == "core_memory_requires_user"
        user_core = await engine.apply(
            owner_id, _proposal(layer="core", content="user core"), actor="user"
        )
        assert user_core.applied is True
        assert user_core.memory is not None
        core_update = await engine.apply(
            owner_id,
            _proposal(
                op="update",
                layer="core",
                content="auto core update",
                existing_id=user_core.memory.id,
                expected_version=1,
            ),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert core_update.reason == "core_memory_requires_user"

        inferred = review.memory
        assert inferred is not None
        promoted = await engine.apply(
            owner_id,
            _proposal(
                op="update",
                type=inferred.type,
                area=inferred.area,
                layer=inferred.layer,
                scope_kind=inferred.scope_kind,
                content="promoted inferred",
                fact_kind="explicit",
                existing_id=inferred.id,
                expected_version=inferred.version,
            ),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert promoted.applied is False
        assert promoted.reason == "inferred_promotion_requires_user"

    import asyncio

    asyncio.run(run())


def test_duplicate_merge_conflict_revision_version_and_tombstone() -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryMemoryStore()
    engine = MemoryEngine(store, clock=lambda: now)

    async def run() -> None:
        first = await engine.apply(
            owner_id,
            _proposal(content="User likes synthetic tea."),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert first.applied is True and first.memory is not None
        memory = first.memory
        assert memory.version == 1

        duplicate = await engine.apply(
            owner_id,
            _proposal(
                content="  user   likes synthetic tea. ",
                importance=0.9,
                sources=(
                    MemorySource(
                        source_kind="conversation",
                        source_character_id=_CHARACTER_ID,
                        conversation_id=_CONVERSATION_ID,
                        turn_id=_TURN_ID,
                        source_time=now,
                        citation_label="duplicate",
                    ),
                ),
            ),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert duplicate.applied is True
        assert duplicate.kind == "merged"
        assert duplicate.memory is not None
        assert duplicate.memory.id == memory.id
        assert duplicate.memory.version == 2
        assert len(duplicate.memory.sources) == 2
        assert duplicate.memory.importance == pytest.approx(0.9)

        revision = await engine.apply(
            owner_id,
            _proposal(
                op="update",
                content="User likes synthetic green tea.",
                existing_id=memory.id,
                expected_version=2,
                reason="refined",
            ),
            actor="user",
        )
        assert revision.applied is True and revision.memory is not None
        assert revision.memory.version == 3
        history = await engine.history(owner_id, memory.id)
        assert [item.reason for item in history] == [
            "synthetic",
            "synthetic",
            "refined",
        ]
        assert history[1].parent_id == history[0].id
        assert history[2].parent_id == history[1].id

        with pytest.raises(MemoryConflict):
            await engine.apply(
                owner_id,
                _proposal(
                    op="update",
                    content="stale",
                    existing_id=memory.id,
                    expected_version=2,
                ),
                actor="user",
            )

        conflict = await engine.apply(
            owner_id,
            _proposal(
                op="contradict",
                content="User dislikes synthetic green tea.",
                existing_id=memory.id,
                expected_version=3,
            ),
            actor="user",
        )
        assert conflict.applied is True
        assert conflict.kind == "contradicts"
        assert conflict.conflicts == (memory.id,)
        assert len(conflict.links) == 1
        assert conflict.links[0].kind == "contradicts"
        assert conflict.memory is not None
        links = await engine.links(owner_id, memory.id)
        assert len(links) == 1

        pinned = await engine.apply(
            owner_id,
            _proposal(
                op="pin",
                pinned=True,
                existing_id=memory.id,
                expected_version=3,
            ),
            actor="user",
        )
        assert pinned.applied is True and pinned.memory is not None
        assert pinned.memory.pinned is True
        assert pinned.memory.version == 4

        deleted = await engine.apply(
            owner_id,
            _proposal(op="delete", existing_id=memory.id, expected_version=4),
            actor="user",
        )
        assert deleted.applied is True and deleted.memory is not None
        assert deleted.memory.status == "deleted"
        assert deleted.memory.version == 5

        tombstoned = await engine.apply(
            owner_id,
            _proposal(
                op="update",
                content="revive",
                existing_id=memory.id,
                expected_version=5,
            ),
            actor="user",
        )
        assert tombstoned.applied is False
        assert tombstoned.reason == "tombstoned"

        exported = await engine.export(owner_id)
        assert len(exported.tombstones) == 1
        assert exported.tombstones[0].entity_id == memory.id
        assert exported.tombstones[0].propagation_state == "propagated"
        # Deletion purges revisions and links of the deleted memory only.
        assert all(item.memory_id != memory.id for item in exported.revisions)
        assert all(
            link.from_memory_id != memory.id and link.to_memory_id != memory.id
            for link in exported.links
        )

        with pytest.raises(MemoryMissing):
            await engine.get(owner_id, uuid4())

    import asyncio

    asyncio.run(run())


def test_validity_and_scope_filtering_before_retrieval() -> None:
    owner_id = uuid4()
    character_a, character_b = uuid4(), uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryMemoryStore()
    engine = MemoryEngine(store, clock=lambda: now)

    async def run() -> None:
        await engine.apply(
            owner_id,
            _proposal(
                content="shared preference",
                valid_from=now - timedelta(days=1),
                valid_to=now + timedelta(days=1),
            ),
            actor="user",
        )
        await engine.apply(
            owner_id,
            _proposal(
                content="expired preference",
                valid_to=now - timedelta(days=1),
            ),
            actor="user",
        )
        await engine.apply(
            owner_id,
            _proposal(
                content="character A secret",
                type="relational",
                area="self",
                scope_kind="character",
                character_id=character_a,
            ),
            actor="user",
        )
        await engine.apply(
            owner_id,
            _proposal(
                content="character B secret",
                type="relational",
                area="self",
                scope_kind="character",
                character_id=character_b,
            ),
            actor="user",
        )
        visible_a = await engine.search(
            owner_id, MemoryQuery(limit=20), allowed_character_id=character_a
        )
        assert {item.content for item in visible_a} == {
            "shared preference",
            "expired preference",
            "character A secret",
        }
        shared_only = await engine.search(
            owner_id,
            MemoryQuery(limit=20, include_shared=True),
            allowed_character_id=None,
        )
        assert {item.content for item in shared_only} == {
            "shared preference",
            "expired preference",
        }
        expired = await engine.search(
            owner_id,
            MemoryQuery(limit=20, include_expired=True),
            allowed_character_id=None,
        )
        assert "expired preference" in {item.content for item in expired}
        mid = await engine.search(
            owner_id,
            MemoryQuery(limit=20, valid_at=now - timedelta(hours=12)),
            allowed_character_id=None,
        )
        assert {item.content for item in mid} == {"shared preference"}
        earlier = await engine.search(
            owner_id,
            MemoryQuery(limit=20, valid_at=now - timedelta(days=2)),
            allowed_character_id=None,
        )
        assert {item.content for item in earlier} == {"expired preference"}

    import asyncio

    asyncio.run(run())


def test_memory_role_extracts_evidence_backed_proposals() -> None:
    character_id = uuid4()
    turn_id = uuid4()
    conversation_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    role = MemoryRole()
    proposals = role.propose(
        MemoryTurnContext(
            character_id=character_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            user_text="저는 재즈를 좋아해요. 너를 좋아해. 어제 공원에 갔어요.",
            source_time=now,
        )
    )
    by_type = {proposal.type: proposal for proposal in proposals}
    assert set(by_type) == {"semantic", "relational", "episodic"}
    assert by_type["semantic"].scope_kind == "owner_shared"
    assert by_type["semantic"].fact_kind == "explicit"
    assert by_type["relational"].scope_kind == "character"
    assert by_type["relational"].character_id == character_id
    assert by_type["episodic"].type == "episodic"
    assert all(proposal.sources[0].turn_id == turn_id for proposal in proposals)
    assert all(
        proposal.sources[0].conversation_id == conversation_id for proposal in proposals
    )
    assert all(
        proposal.sources[0].source_character_id == character_id
        for proposal in proposals
    )


def test_memory_delete_propagates_to_revisions_links_tombstone_and_outbox() -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    store = InMemoryMemoryStore()
    engine = MemoryEngine(store, clock=lambda: now)

    async def run() -> None:
        created = await engine.apply(
            owner_id, _proposal(content="User prefers synthetic tea."), actor="user"
        )
        assert created.memory is not None
        original = created.memory
        contradicted = await engine.apply(
            owner_id,
            _proposal(
                op="contradict",
                content="User prefers synthetic coffee.",
                existing_id=original.id,
                expected_version=original.version,
            ),
            actor="user",
        )
        assert contradicted.applied is True
        assert len(await engine.links(owner_id, original.id)) == 1
        assert len(await engine.history(owner_id, original.id)) == 1

        deleted = await engine.apply(
            owner_id,
            _proposal(
                op="delete",
                content="",
                existing_id=original.id,
                expected_version=original.version,
            ),
            actor="user",
        )
        assert deleted.applied is True
        assert deleted.memory is not None
        assert deleted.memory.status == "deleted"

        # Deleted memory revisions and links are purged as part of deletion propagation.
        assert await engine.history(owner_id, original.id) == []
        assert await engine.links(owner_id, original.id) == []
        exported = await engine.export(owner_id)
        tombstone = next(
            item for item in exported.tombstones if item.entity_id == original.id
        )
        assert tombstone.propagation_state == "propagated"
        assert len(store.outbox) == 1
        event = store.outbox[0]
        assert event.topic == "memory.deleted"
        assert event.entity_id == original.id
        assert event.version == deleted.memory.version
        assert event.scope_kind == "owner_shared"

    import asyncio

    asyncio.run(run())


def test_automatic_create_skips_tombstoned_memory_and_user_can_recreate() -> None:
    import asyncio

    async def run() -> None:
        owner_id = uuid4()
        now = datetime(2026, 12, 22, tzinfo=UTC)
        store = InMemoryMemoryStore()
        engine = MemoryEngine(store, clock=lambda: now)
        created = await engine.apply(owner_id, _proposal(), actor="user")
        assert created.applied is True
        assert created.memory is not None
        memory = created.memory
        deleted = await engine.apply(
            owner_id,
            _proposal(
                op="delete",
                existing_id=memory.id,
                expected_version=memory.version,
            ),
            actor="user",
        )
        assert deleted.applied is True

        recreated = await engine.apply(
            owner_id,
            _proposal(content="  USER   prefers synthetic tea. "),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert recreated.applied is False
        assert recreated.kind == "skipped"
        assert recreated.reason == "tombstoned"
        assert recreated.memory is not None
        assert recreated.memory.id == memory.id
        assert (
            await engine.search(
                owner_id, MemoryQuery(), allowed_character_id=_CHARACTER_ID
            )
            == []
        )

        # Explicit user creation is still allowed after deletion.
        user_created = await engine.apply(owner_id, _proposal(), actor="user")
        assert user_created.applied is True
        assert user_created.memory is not None
        assert user_created.memory.id != memory.id

    asyncio.run(run())


@pytest.mark.parametrize("op", ["delete", "pin"])
def test_non_user_cannot_delete_or_pin_core_memory(op: str) -> None:
    import asyncio

    async def run() -> None:
        owner_id = uuid4()
        now = datetime(2026, 12, 22, tzinfo=UTC)
        store = InMemoryMemoryStore()
        engine = MemoryEngine(store, clock=lambda: now)
        created = await engine.apply(
            owner_id,
            _proposal(
                scope_kind="character",
                character_id=_CHARACTER_ID,
                type="relational",
                area="self",
                layer="core",
                pinned=False,
            ),
            actor="user",
        )
        assert created.applied is True
        assert created.memory is not None
        memory = created.memory
        assert memory.layer == "core"

        outcome = await engine.apply(
            owner_id,
            _proposal(
                op=op,
                scope_kind="character",
                character_id=_CHARACTER_ID,
                type="relational",
                area="self",
                layer="long_term",
                pinned=True,
                existing_id=memory.id,
                expected_version=memory.version,
            ),
            actor="memory_role",
            origin_character_id=_CHARACTER_ID,
            origin_conversation_id=_CONVERSATION_ID,
            origin_turn_id=_TURN_ID,
        )
        assert outcome.applied is False
        assert outcome.kind == "skipped"
        assert outcome.reason == "core_memory_requires_user"
        assert outcome.memory is not None
        assert outcome.memory.id == memory.id
        current = await engine.get(owner_id, memory.id)
        assert current.status == "active"
        assert current.pinned is False
        assert current.version == memory.version

    asyncio.run(run())
