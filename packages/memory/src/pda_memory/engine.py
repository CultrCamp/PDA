"""Domain services for evidence-based memory and mutable personality traits."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pda_logging import LogLevel, get_logger
from pda_logging.timing import MonotonicTimer
from pda_memory.model import (
    FactKind,
    MemoryAccessScope,
    MemoryActor,
    MemoryConflict,
    MemoryExport,
    MemoryLimits,
    MemoryLink,
    MemoryMissing,
    MemoryOutcome,
    MemoryProposal,
    MemoryQuery,
    MemoryRecord,
    MemoryRevision,
    MemorySource,
    MemoryStatus,
    MemoryUnavailable,
    PersonalityConflict,
    PersonalityExperienceContext,
    PersonalityLimits,
    PersonalityOutcome,
    PersonalityProposal,
    PersonalityState,
    PersonalityTraits,
    PersonalityVersion,
    RelationshipDelta,
    RelationshipExpression,
)
from pda_memory.observability import (
    emit_memory_apply_finished,
    emit_search_failed,
    emit_search_finished,
)
from pda_memory.store import (
    MemoryStore,
    PersonalityStore,
)

_CORE_TYPES = {"episodic", "relational", "self"}
_PERSONALITY_LOGGER = get_logger("personality")
_PERSONALITY_SKIP_REASONS = frozenset(
    {
        "not_owner",
        "duplicate",
        "temporary",
        "clamped",
        "character_missing",
        "persona_missing",
        "no_change",
        "not_eligible",
    }
)


def _emit_personality_apply_skipped(
    *,
    reason: str,
    trigger: str = "experience",
    state_version: int = 0,
    clamped: bool = False,
    temporary: bool = False,
) -> None:
    safe_reason = reason if reason in _PERSONALITY_SKIP_REASONS else "unknown"
    safe_trigger = trigger if trigger in {"experience", "user_edit", "unknown"} else "unknown"
    safe_version = max(0, int(state_version)) if isinstance(state_version, int) else 0
    if safe_reason == "not_owner":
        outcome = "denied"
    elif safe_reason in {"character_missing", "persona_missing"}:
        outcome = "failed"
    elif safe_reason == "clamped":
        outcome = "clamped"
    else:
        outcome = "skipped"
    if outcome in {"denied", "failed"}:
        level = LogLevel.WARNING
    elif safe_reason in {"temporary", "no_change"}:
        level = LogLevel.TRACE
    else:
        level = LogLevel.INFO
    fields: dict[str, object] = {
        "reason": safe_reason,
        "trigger": safe_trigger,
        "state_version": safe_version,
        "clamped": bool(clamped or safe_reason == "clamped"),
        "commit_boundary": "temporary" if temporary else "turn_commit",
    }
    try:
        _PERSONALITY_LOGGER.emit(
            "personality.apply.skipped",
            level=level,
            message="personality apply skipped",
            outcome=outcome,
            reason=safe_reason,
            fields=fields,
            trace={} if temporary else None,
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break memory paths
        return


def _clamp(value: float, low: float, high: float) -> float:
    if not math.isfinite(value):
        return low
    return max(low, min(high, value))


class MemoryEngine:
    """Validates typed proposals and enforces scope, provenance and version rules."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        limits: MemoryLimits | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self.limits = limits or MemoryLimits()
        self._clock = clock or (lambda: datetime.now(UTC))

    async def apply(
        self,
        owner_id: UUID,
        proposal: MemoryProposal,
        *,
        actor: MemoryActor,
        origin_character_id: UUID | None = None,
        origin_conversation_id: UUID | None = None,
        origin_turn_id: UUID | None = None,
        temporary: bool = False,
        now: datetime | None = None,
    ) -> MemoryOutcome:
        """Apply a proposal; automatic origins must come from trusted server state.

        Conversation sources can cite only the supplied originating turn. User
        operations rely on the caller's explicit resource authorization instead.
        """
        at = now or self._clock()
        if temporary:
            outcome = MemoryOutcome(
                applied=False, kind="skipped", reason="temporary_conversation"
            )
        else:
            try:
                outcome = await self._apply(
                    owner_id,
                    proposal,
                    actor=actor,
                    origin_character_id=origin_character_id,
                    origin_conversation_id=origin_conversation_id,
                    origin_turn_id=origin_turn_id,
                    now=at,
                )
            except MemoryConflict:
                emit_memory_apply_finished(
                    action="skipped",
                    applied=False,
                    reason="version_conflict",
                    conflict_count=1,
                )
                raise
        memory = outcome.memory
        version = memory.version if memory is not None else 0
        emit_memory_apply_finished(
            action=outcome.kind,
            applied=outcome.applied,
            reason=outcome.reason,
            version=version,
            revision=version,
            conflict_count=len(outcome.conflicts),
            temporary=temporary,
        )
        return outcome

    async def _apply(
        self,
        owner_id: UUID,
        proposal: MemoryProposal,
        *,
        actor: MemoryActor,
        origin_character_id: UUID | None,
        origin_conversation_id: UUID | None,
        origin_turn_id: UUID | None,
        now: datetime,
    ) -> MemoryOutcome:
        invalid = self._scope_error(proposal, actor=actor)
        if invalid is not None:
            return MemoryOutcome(applied=False, kind="skipped", reason=invalid)
        if actor != "user":
            if origin_character_id is None:
                return MemoryOutcome(
                    applied=False, kind="skipped", reason="trusted_origin_required"
                )
            if proposal.origin_character_id != origin_character_id or (
                proposal.scope_kind == "character"
                and proposal.character_id != origin_character_id
            ):
                return MemoryOutcome(
                    applied=False, kind="skipped", reason="origin_character_mismatch"
                )
            for source in proposal.sources:
                if source.source_character_id not in {None, origin_character_id}:
                    return MemoryOutcome(
                        applied=False,
                        kind="skipped",
                        reason="source_character_mismatch",
                    )
                has_conversation_source = source.source_kind == "conversation" or any(
                    pointer is not None
                    for pointer in (
                        source.conversation_id,
                        source.turn_id,
                        source.message_id,
                    )
                )
                if has_conversation_source and (
                    origin_conversation_id is None
                    or origin_turn_id is None
                    or source.source_character_id != origin_character_id
                    or source.conversation_id != origin_conversation_id
                    or source.turn_id != origin_turn_id
                    or source.message_id is not None
                    or source.ref_id is not None
                ):
                    return MemoryOutcome(
                        applied=False, kind="skipped", reason="source_origin_mismatch"
                    )

        if proposal.op == "create":
            return await self._create(owner_id, proposal, actor=actor, now=now)
        if proposal.op in {"update", "merge"}:
            return await self._update(owner_id, proposal, actor=actor, now=now)
        if proposal.op == "contradict":
            return await self._contradict(owner_id, proposal, actor=actor, now=now)
        if proposal.op == "delete":
            return await self._delete(owner_id, proposal, actor=actor, now=now)
        return await self._pin(owner_id, proposal, actor=actor, now=now)

    def _scope_error(
        self, proposal: MemoryProposal, *, actor: MemoryActor
    ) -> str | None:
        if proposal.scope_kind == "owner_shared":
            if proposal.character_id is not None:
                return "owner_shared_must_not_bind_character"
            if proposal.type in _CORE_TYPES or proposal.area == "self":
                return "character_memory_required"
            if proposal.type == "short_term" and (
                actor != "user" or proposal.op in {"create", "contradict"}
            ):
                return "character_memory_required"
        elif proposal.character_id is None:
            return "character_id_required"
        if proposal.layer == "core" and proposal.fact_kind == "inferred":
            return "inferred_cannot_be_core"
        return None

    def _core_error(
        self, proposal: MemoryProposal, *, actor: MemoryActor, current_layer: str | None
    ) -> str | None:
        if actor == "user":
            return None
        if proposal.layer == "core" or current_layer == "core":
            return "core_memory_requires_user"
        return None

    def _low_confidence(self, proposal: MemoryProposal) -> MemoryOutcome | None:
        if proposal.confidence < self.limits.skip_confidence:
            return MemoryOutcome(
                applied=False, kind="skipped", reason="low_confidence_skip"
            )
        return None

    def _status_for(self, proposal: MemoryProposal) -> MemoryStatus:
        if proposal.confidence < self.limits.review_confidence:
            return "pending_review"
        return "active"

    def _revision(
        self,
        memory_id: UUID,
        proposal: MemoryProposal,
        *,
        parent_id: UUID | None,
        actor: MemoryActor,
        now: datetime,
        sources: tuple[MemorySource, ...] | None = None,
        content: str | None = None,
        fact_kind: FactKind | None = None,
    ) -> MemoryRevision:
        return MemoryRevision(
            id=uuid4(),
            memory_id=memory_id,
            parent_id=parent_id,
            content=content if content is not None else proposal.content.strip(),
            fact_kind=fact_kind or proposal.fact_kind,
            confidence=proposal.confidence,
            valid_from=proposal.valid_from,
            valid_to=proposal.valid_to,
            reason=proposal.reason,
            actor=actor,
            sources=sources if sources is not None else proposal.sources,
            created_at=now,
        )

    async def _create(
        self,
        owner_id: UUID,
        proposal: MemoryProposal,
        *,
        actor: MemoryActor,
        now: datetime,
    ) -> MemoryOutcome:
        core_error = self._core_error(proposal, actor=actor, current_layer=None)
        if core_error is not None:
            return MemoryOutcome(applied=False, kind="skipped", reason=core_error)
        skipped = self._low_confidence(proposal)
        if skipped is not None:
            return skipped

        duplicate = await self._store.find_duplicate(
            owner_id,
            scope_kind=proposal.scope_kind,
            character_id=proposal.character_id,
            area=proposal.area,
            type=proposal.type,
            content=proposal.content,
        )
        if duplicate is not None:
            return await self._merge_duplicate(
                owner_id, duplicate, proposal, actor=actor, now=now
            )
        if actor != "user":
            deleted = await self._store.find_deleted_duplicate(
                owner_id,
                scope_kind=proposal.scope_kind,
                character_id=proposal.character_id,
                area=proposal.area,
                type=proposal.type,
                content=proposal.content,
            )
            if deleted is not None:
                return MemoryOutcome(
                    applied=False,
                    kind="skipped",
                    reason="tombstoned",
                    memory=deleted,
                )

        memory_id = uuid4()
        revision = self._revision(
            memory_id, proposal, parent_id=None, actor=actor, now=now
        )
        status = self._status_for(proposal)
        record = MemoryRecord(
            id=memory_id,
            owner_id=owner_id,
            scope_kind=proposal.scope_kind,
            character_id=proposal.character_id,
            area=proposal.area,
            type=proposal.type,
            layer=proposal.layer,
            content=proposal.content.strip(),
            fact_kind=proposal.fact_kind,
            confidence=proposal.confidence,
            importance=proposal.importance,
            valid_from=proposal.valid_from,
            valid_to=proposal.valid_to,
            pinned=proposal.pinned,
            status=status,
            version=1,
            current_revision_id=revision.id,
            sources=proposal.sources,
            created_at=now,
            updated_at=now,
        )
        created = await self._store.create(owner_id, record, revision, now=now)
        return MemoryOutcome(
            applied=True,
            kind="pending_review" if status == "pending_review" else "created",
            memory=created,
        )

    async def _merge_duplicate(
        self,
        owner_id: UUID,
        existing: MemoryRecord,
        proposal: MemoryProposal,
        *,
        actor: MemoryActor,
        now: datetime,
    ) -> MemoryOutcome:
        if existing.layer == "core" and actor != "user":
            return MemoryOutcome(
                applied=False,
                kind="skipped",
                reason="core_memory_requires_user",
                memory=existing,
            )
        merged_sources = tuple(
            {
                **{str(source): source for source in existing.sources},
                **{str(source): source for source in proposal.sources},
            }.values()
        )
        revision = self._revision(
            existing.id,
            proposal,
            parent_id=existing.current_revision_id,
            actor=actor,
            now=now,
            sources=merged_sources,
            content=existing.content,
            fact_kind=existing.fact_kind,
        )
        fields = {
            "current_revision_id": revision.id,
            "sources": merged_sources,
            "confidence": max(existing.confidence, proposal.confidence),
            "importance": max(existing.importance, proposal.importance),
        }
        updated = await self._store.update(
            owner_id,
            existing.id,
            existing.version,
            fields=fields,
            revision=revision,
            now=now,
        )
        return MemoryOutcome(applied=True, kind="merged", memory=updated)

    async def _load_for_update(
        self, owner_id: UUID, proposal: MemoryProposal
    ) -> MemoryRecord:
        assert proposal.existing_id is not None
        existing = await self._store.get(owner_id, proposal.existing_id)
        if existing is None or (
            existing.scope_kind != proposal.scope_kind
            or existing.character_id != proposal.character_id
            or existing.area != proposal.area
            or existing.type != proposal.type
        ):
            raise MemoryMissing
        return existing

    async def _update(
        self,
        owner_id: UUID,
        proposal: MemoryProposal,
        *,
        actor: MemoryActor,
        now: datetime,
    ) -> MemoryOutcome:
        existing = await self._load_for_update(owner_id, proposal)
        if existing.status == "deleted":
            return MemoryOutcome(
                applied=False,
                kind="skipped",
                reason="tombstoned",
                memory=existing,
            )
        core_error = self._core_error(
            proposal, actor=actor, current_layer=existing.layer
        )
        if core_error is not None:
            return MemoryOutcome(
                applied=False, kind="skipped", reason=core_error, memory=existing
            )
        skipped = self._low_confidence(proposal)
        if skipped is not None:
            return skipped
        if (
            existing.fact_kind == "inferred"
            and proposal.fact_kind != "inferred"
            and actor != "user"
        ):
            return MemoryOutcome(
                applied=False,
                kind="skipped",
                reason="inferred_promotion_requires_user",
                memory=existing,
            )
        if existing.version != proposal.expected_version:
            raise MemoryConflict("memory_version_conflict")

        revision = self._revision(
            existing.id,
            proposal,
            parent_id=existing.current_revision_id,
            actor=actor,
            now=now,
        )
        fields = {
            "content": proposal.content.strip(),
            "fact_kind": proposal.fact_kind,
            "confidence": proposal.confidence,
            "importance": proposal.importance,
            "valid_from": proposal.valid_from,
            "valid_to": proposal.valid_to,
            "pinned": proposal.pinned,
            "layer": proposal.layer,
            "status": self._status_for(proposal),
            "current_revision_id": revision.id,
            "sources": proposal.sources,
        }
        updated = await self._store.update(
            owner_id,
            existing.id,
            existing.version,
            fields=fields,
            revision=revision,
            now=now,
        )
        return MemoryOutcome(
            applied=True,
            kind="merged" if proposal.op == "merge" else "updated",
            memory=updated,
        )

    async def _contradict(
        self,
        owner_id: UUID,
        proposal: MemoryProposal,
        *,
        actor: MemoryActor,
        now: datetime,
    ) -> MemoryOutcome:
        existing = await self._load_for_update(owner_id, proposal)
        if existing.status == "deleted":
            return MemoryOutcome(
                applied=False, kind="skipped", reason="tombstoned", memory=existing
            )
        if existing.version != proposal.expected_version:
            raise MemoryConflict("memory_version_conflict")
        core_error = self._core_error(proposal, actor=actor, current_layer=None)
        if core_error is not None:
            return MemoryOutcome(applied=False, kind="skipped", reason=core_error)
        skipped = self._low_confidence(proposal)
        if skipped is not None:
            return skipped

        memory_id = uuid4()
        revision = self._revision(
            memory_id, proposal, parent_id=None, actor=actor, now=now
        )
        status = self._status_for(proposal)
        record = MemoryRecord(
            id=memory_id,
            owner_id=owner_id,
            scope_kind=proposal.scope_kind,
            character_id=proposal.character_id,
            area=proposal.area,
            type=proposal.type,
            layer=proposal.layer,
            content=proposal.content.strip(),
            fact_kind=proposal.fact_kind,
            confidence=proposal.confidence,
            importance=proposal.importance,
            valid_from=proposal.valid_from,
            valid_to=proposal.valid_to,
            pinned=proposal.pinned,
            status=status,
            version=1,
            current_revision_id=revision.id,
            sources=proposal.sources,
            created_at=now,
            updated_at=now,
        )
        created = await self._store.create(owner_id, record, revision, now=now)
        link = await self._store.add_link(
            owner_id,
            MemoryLink(
                id=uuid4(),
                from_memory_id=created.id,
                to_memory_id=existing.id,
                kind="contradicts",
                created_at=now,
            ),
        )
        return MemoryOutcome(
            applied=True,
            kind="contradicts",
            memory=created,
            links=(link,),
            conflicts=(existing.id,),
        )

    async def _delete(
        self,
        owner_id: UUID,
        proposal: MemoryProposal,
        *,
        actor: MemoryActor,
        now: datetime,
    ) -> MemoryOutcome:
        existing = await self._load_for_update(owner_id, proposal)
        if existing.status == "deleted":
            return MemoryOutcome(
                applied=False, kind="skipped", reason="tombstoned", memory=existing
            )
        core_error = self._core_error(
            proposal, actor=actor, current_layer=existing.layer
        )
        if core_error is not None:
            return MemoryOutcome(
                applied=False, kind="skipped", reason=core_error, memory=existing
            )
        if existing.version != proposal.expected_version:
            raise MemoryConflict("memory_version_conflict")
        deleted = await self._store.delete(
            owner_id, existing.id, existing.version, now=now
        )
        return MemoryOutcome(applied=True, kind="deleted", memory=deleted)

    async def _pin(
        self,
        owner_id: UUID,
        proposal: MemoryProposal,
        *,
        actor: MemoryActor,
        now: datetime,
    ) -> MemoryOutcome:
        existing = await self._load_for_update(owner_id, proposal)
        if existing.status == "deleted":
            return MemoryOutcome(
                applied=False, kind="skipped", reason="tombstoned", memory=existing
            )
        core_error = self._core_error(
            proposal, actor=actor, current_layer=existing.layer
        )
        if core_error is not None:
            return MemoryOutcome(
                applied=False, kind="skipped", reason=core_error, memory=existing
            )
        if existing.version != proposal.expected_version:
            raise MemoryConflict("memory_version_conflict")
        updated = await self._store.update(
            owner_id,
            existing.id,
            existing.version,
            fields={"pinned": proposal.pinned},
            revision=None,
            now=now,
        )
        return MemoryOutcome(applied=True, kind="pinned", memory=updated)

    async def search(
        self,
        owner_id: UUID,
        query: MemoryQuery,
        *,
        allowed_character_id: UUID | None,
        now: datetime | None = None,
        character_id: UUID | None = None,
    ) -> list[MemoryRecord]:
        timer = MonotonicTimer()
        at = now or self._clock()
        bounded = query.model_copy(
            update={"limit": min(query.limit, self.limits.max_limit)}
        )
        try:
            records = await self._store.list_records(
                owner_id,
                bounded,
                allowed_character_id=allowed_character_id,
                now=at,
                character_id=character_id,
            )
            if records:
                await self._store.touch(owner_id, [item.id for item in records], at)
        except Exception as error:
            emit_search_failed(
                scope_valid=True,
                scope_result="allowed",
                candidate_count=0,
                result_count=0,
                index_version=0,
                reason=(
                    "memory_unavailable"
                    if isinstance(error, MemoryUnavailable)
                    else "search_failed"
                ),
                duration_ms=timer.stop(),
            )
            raise
        emit_search_finished(
            scope_valid=True,
            scope_result="allowed",
            candidate_count=len(records),
            result_count=len(records),
            index_version=0,
            reason="ok",
            duration_ms=timer.stop(),
        )
        return records

    async def get(self, owner_id: UUID, memory_id: UUID) -> MemoryRecord:
        record = await self._store.get(owner_id, memory_id)
        if record is None:
            raise MemoryMissing
        return record

    async def history(self, owner_id: UUID, memory_id: UUID) -> list[MemoryRevision]:
        return await self._store.revisions(owner_id, memory_id)

    async def links(self, owner_id: UUID, memory_id: UUID) -> list[MemoryLink]:
        return await self._store.links(owner_id, memory_id)

    async def export(
        self, owner_id: UUID, *, scope: MemoryAccessScope | None = None
    ) -> MemoryExport:
        return await self._store.export(owner_id, self._clock(), scope=scope)


class PersonalityEngine:
    """Applies bounded mutable-trait changes with optimistic versions and history."""

    def __init__(
        self,
        store: PersonalityStore,
        *,
        limits: PersonalityLimits | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self.limits = limits or PersonalityLimits()
        self._clock = clock or (lambda: datetime.now(UTC))

    @property
    def store(self) -> PersonalityStore:
        return self._store

    async def current(self, owner_id: UUID, character_id: UUID) -> PersonalityState:
        return await self._store.current(owner_id, character_id)

    async def history(
        self, owner_id: UUID, character_id: UUID, limit: int = 50
    ) -> list[PersonalityVersion]:
        return await self._store.history(owner_id, character_id, limit)

    async def edit(
        self,
        owner_id: UUID,
        character_id: UUID,
        expected_version: int,
        traits: PersonalityTraits,
        *,
        reason: str = "",
        now: datetime | None = None,
    ) -> PersonalityState:
        at = now or self._clock()
        return await self._store.update(
            owner_id,
            character_id,
            expected_version,
            traits,
            editor="user",
            reason=reason,
            now=at,
        )

    async def base_history(self, owner_id: UUID, character_id: UUID, limit: int = 50):
        return await self._store.base_history(owner_id, character_id, limit)

    async def restore_base(
        self,
        owner_id: UUID,
        character_id: UUID,
        target_version: int,
        expected_version: int,
        *,
        trace_id: UUID,
        now: datetime | None = None,
    ):
        at = now or self._clock()
        return await self._store.restore_base(
            owner_id,
            character_id,
            target_version,
            expected_version,
            trace_id=trace_id,
            now=at,
        )

    async def restore(
        self,
        owner_id: UUID,
        character_id: UUID,
        target_version: int,
        expected_version: int,
        *,
        now: datetime | None = None,
    ) -> PersonalityState:
        at = now or self._clock()
        target = await self._store.version(owner_id, character_id, target_version)
        if target is None:
            raise PersonalityConflict("personality_version_missing")
        return await self._store.update(
            owner_id,
            character_id,
            expected_version,
            target.traits,
            editor="user",
            reason=f"restored from v{target_version}",
            now=at,
        )

    async def experience(
        self,
        owner_id: UUID,
        character_id: UUID,
        event_id: UUID,
        proposal: PersonalityProposal,
        *,
        context: PersonalityExperienceContext,
        now: datetime | None = None,
    ) -> PersonalityOutcome:
        at = now or self._clock()
        state = await self._store.current(owner_id, character_id)
        if not self._eligible(context):
            reason = "temporary" if context.temporary else "not_eligible"
            _emit_personality_apply_skipped(
                reason=reason,
                state_version=state.version,
                temporary=context.temporary,
            )
            return PersonalityOutcome(applied=False, reason="not_eligible", state=state)
        window_started = state.window_started_at
        used = state.window_delta
        if (
            window_started is None
            or (at - window_started).total_seconds() > self.limits.window_seconds
        ):
            window_started = at
            used = RelationshipDelta()
        delta, clamped = self._bounded_delta(used, proposal.relationship_delta)
        traits, changed = self._bounded_traits(state.traits, proposal)
        new_relationship = RelationshipExpression(
            warmth=_clamp(state.traits.relationship.warmth + delta.warmth, 0.0, 1.0),
            playfulness=_clamp(
                state.traits.relationship.playfulness + delta.playfulness, 0.0, 1.0
            ),
            formality=_clamp(
                state.traits.relationship.formality + delta.formality, 0.0, 1.0
            ),
        )
        traits = traits.model_copy(update={"relationship": new_relationship})
        if not changed and delta == RelationshipDelta():
            _emit_personality_apply_skipped(
                reason="no_change", state_version=state.version
            )
            return PersonalityOutcome(applied=False, reason="no_change", state=state)
        new_window = RelationshipDelta(
            warmth=used.warmth + delta.warmth,
            playfulness=used.playfulness + delta.playfulness,
            formality=used.formality + delta.formality,
        )
        updated, applied = await self._store.apply_experience(
            owner_id,
            character_id,
            event_id,
            traits,
            window_started_at=window_started,
            window_delta=new_window.model_dump(),
            expected_version=state.version,
            reason=proposal.reason,
            now=at,
        )
        if not applied:
            _emit_personality_apply_skipped(
                reason="duplicate", state_version=updated.version
            )
            return PersonalityOutcome(applied=False, reason="duplicate", state=updated)
        if clamped:
            _emit_personality_apply_skipped(
                reason="clamped",
                state_version=updated.version,
                clamped=True,
            )
        return PersonalityOutcome(
            applied=True,
            reason="clamped" if clamped else "applied",
            state=updated,
        )

    def _eligible(self, context: PersonalityExperienceContext) -> bool:
        return (
            context.status == "completed"
            and not context.temporary
            and context.context == "general"
            and bool(context.user_text.strip())
        )

    def _bounded_delta(
        self, used: RelationshipDelta, proposed: RelationshipDelta
    ) -> tuple[RelationshipDelta, bool]:
        clamped = False
        values: dict[str, float] = {}
        for name in ("warmth", "playfulness", "formality"):
            proposed_value = getattr(proposed, name)
            step = min(
                max(-self.limits.max_relationship_step[name], proposed_value),
                self.limits.max_relationship_step[name],
            )
            remaining = max(
                0.0, self.limits.window_max[name] - abs(getattr(used, name))
            )
            bounded = max(-remaining, min(remaining, step))
            if not math.isclose(bounded, proposed_value, abs_tol=1e-9):
                clamped = True
            values[name] = bounded
        return RelationshipDelta(**values), clamped

    def _bounded_traits(
        self, current: PersonalityTraits, proposal: PersonalityProposal
    ) -> tuple[PersonalityTraits, bool]:
        changed = False

        def update_items(
            current_items: tuple[str, ...],
            added: tuple[str, ...],
            removed: tuple[str, ...],
            *,
            cap: int,
        ) -> tuple[tuple[str, ...], bool]:
            items = list(current_items)
            touched = False
            for item in removed:
                match = next(
                    (
                        existing
                        for existing in items
                        if existing.casefold() == item.casefold()
                    ),
                    None,
                )
                if match is not None:
                    items.remove(match)
                    touched = True
            for item in added:
                if len(items) >= cap:
                    continue
                if any(existing.casefold() == item.casefold() for existing in items):
                    continue
                items.append(item)
                touched = True
            return tuple(items), touched

        tags, tags_changed = update_items(
            current.tone_tags,
            proposal.tone_tags_add,
            proposal.tone_tags_remove,
            cap=self.limits.max_tags,
        )
        tastes, tastes_changed = update_items(
            current.tastes,
            proposal.tastes_add,
            proposal.tastes_remove,
            cap=self.limits.max_items,
        )
        habits, habits_changed = update_items(
            current.habits,
            proposal.habits_add,
            proposal.habits_remove,
            cap=self.limits.max_items,
        )
        changed = tags_changed or tastes_changed or habits_changed
        return (
            current.model_copy(
                update={
                    "tone_tags": tags,
                    "tastes": tastes,
                    "habits": habits,
                }
            ),
            changed,
        )
