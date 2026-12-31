"""Deterministic role adapters and real memory/emotion context sources."""

from __future__ import annotations

from typing import Literal, Protocol, cast
from uuid import UUID

from pda_agent_runtime.specialist.executor import (
    RoleExecutionResult,
    RoleExecutionStatus,
    SpecialistRequest,
)
from pda_agent_runtime.specialist.types import (
    EmotionContextItem,
    EmotionContextScope,
    MemoryContextItem,
    MemorySearchScope,
)
from pda_agents import (
    AgentManifest,
    AgentRole,
    EmotionDeltaProposal,
    EmotionInput,
    EmotionOutput,
    MemoryCandidate,
    MemoryInput,
    MemoryOutput,
    RoleInputBase,
    validate_role_output,
)
from pda_emotion import EmotionEngine, EmotionRole, TurnEmotionContext
from pda_memory import (
    MEMORY_AREAS,
    MemoryArea,
    MemoryQuery,
    MemoryRole,
    MemoryTurnContext,
)
from pda_memory.model import MemoryProposal, MemoryRecord
from pda_scheduler import JobUsage

type _CandidateOp = Literal["create", "update", "delete", "skip"]

_CANDIDATE_OPS: dict[str, _CandidateOp] = {
    "create": "create",
    "update": "update",
    "delete": "delete",
    "skip": "skip",
}


class _MemorySearchEngine(Protocol):
    async def search(
        self,
        owner_id: UUID,
        query: MemoryQuery,
        *,
        allowed_character_id: UUID | None,
    ) -> list[MemoryRecord]: ...


def _parse_uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except TypeError, ValueError:
        return None


def _source_ids(proposal: MemoryProposal) -> list[str]:
    ids: list[str] = []
    for source in proposal.sources:
        for candidate in (
            source.ref_id,
            source.turn_id,
            source.conversation_id,
            source.message_id,
        ):
            if candidate is not None:
                ids.append(str(candidate))
                break
        else:
            if source.citation_label:
                ids.append(source.citation_label)
    return ids


def _candidate(proposal: MemoryProposal) -> MemoryCandidate:
    op = _CANDIDATE_OPS.get(proposal.op, "update")
    return MemoryCandidate(
        op=op,
        type=proposal.type,
        area=proposal.area,
        scope_kind=proposal.scope_kind,
        character_id=(
            str(proposal.character_id) if proposal.character_id is not None else None
        ),
        origin_character_id=(
            str(proposal.origin_character_id)
            if proposal.origin_character_id is not None
            else None
        ),
        content=proposal.content,
        source_ids=_source_ids(proposal),
        fact_kind=proposal.fact_kind,
        confidence=proposal.confidence,
        importance=proposal.importance,
        existing_id=(
            str(proposal.existing_id) if proposal.existing_id is not None else None
        ),
        expected_version=proposal.expected_version,
    )


class MemoryRoleAdapter:
    """Deterministic Memory role: no LLM calls, no writes, temporary skips."""

    async def execute(
        self,
        request: SpecialistRequest,
        *,
        manifest: AgentManifest,
        input_data: RoleInputBase,
    ) -> RoleExecutionResult:
        del manifest
        if not isinstance(input_data, MemoryInput):
            return RoleExecutionResult(
                status=RoleExecutionStatus.FAILED,
                role=AgentRole.MEMORY,
                error_code="invalid_input",
                checkpoint_ref=request.checkpoint_ref,
            )
        temporary = input_data.temporary or request.intake.temporary
        if temporary:
            output = MemoryOutput(candidates=[], conflicts=[], skip_reason="temporary")
        else:
            origin = (
                _parse_uuid(input_data.origin_character_id)
                or request.intake.origin_character_id
            )
            context = MemoryTurnContext(
                character_id=origin,
                conversation_id=request.intake.job_id,
                turn_id=request.intake.trace_id,
                user_text=input_data.content,
                assistant_text="",
            )
            proposals = MemoryRole().propose(context)
            output = MemoryOutput(
                candidates=[_candidate(proposal) for proposal in proposals],
                conflicts=[],
                skip_reason=None,
            )
        validated = validate_role_output(AgentRole.MEMORY, output.model_dump_json())
        return RoleExecutionResult(
            status=RoleExecutionStatus.SUCCEEDED,
            role=AgentRole.MEMORY,
            output=validated,
            sanitized_result=dict(validated.model_dump(mode="json")),
            attempts=1,
            steps=1,
            usage=JobUsage(),
            checkpoint_ref=request.checkpoint_ref,
            cancel_confirmed=None,
        )


class EmotionRoleAdapter:
    """Deterministic Emotion role: bounded proposal only, no LLM calls."""

    async def execute(
        self,
        request: SpecialistRequest,
        *,
        manifest: AgentManifest,
        input_data: RoleInputBase,
    ) -> RoleExecutionResult:
        del manifest
        if not isinstance(input_data, EmotionInput):
            return RoleExecutionResult(
                status=RoleExecutionStatus.FAILED,
                role=AgentRole.EMOTION,
                error_code="invalid_input",
                checkpoint_ref=request.checkpoint_ref,
            )
        temporary = input_data.temporary or request.intake.temporary
        if temporary:
            output = EmotionOutput(
                delta=EmotionDeltaProposal(),
                expression_id=None,
                motion=None,
                speech_style=None,
                reason_summary="temporary",
            )
        else:
            proposal = EmotionRole().propose(
                TurnEmotionContext(
                    user_text=f"{input_data.event_type}\n{input_data.context}".strip(),
                    assistant_text="",
                    work_context=input_data.mode == "work",
                    temporary=False,
                )
            )
            expression = proposal.expression
            output = EmotionOutput(
                delta=EmotionDeltaProposal(
                    valence=proposal.delta.valence,
                    arousal=proposal.delta.arousal,
                    dominance=proposal.delta.dominance,
                    energy=proposal.delta.energy,
                    affection=proposal.delta.affection,
                    familiarity=proposal.delta.familiarity,
                ),
                expression_id=(
                    expression.expression
                    if expression is not None and expression.expression is not None
                    else None
                ),
                motion=(
                    expression.motion
                    if expression is not None and expression.motion is not None
                    else None
                ),
                speech_style=(
                    expression.voice_style
                    if expression is not None and expression.voice_style is not None
                    else None
                ),
                reason_summary=proposal.reason,
            )
        validated = validate_role_output(AgentRole.EMOTION, output.model_dump_json())
        return RoleExecutionResult(
            status=RoleExecutionStatus.SUCCEEDED,
            role=AgentRole.EMOTION,
            output=validated,
            sanitized_result=dict(validated.model_dump(mode="json")),
            attempts=1,
            steps=1,
            usage=JobUsage(),
            checkpoint_ref=request.checkpoint_ref,
            cancel_confirmed=None,
        )


class MemoryEngineContextSource:
    """Read-only scoped recall backed by the Memory domain engine."""

    def __init__(self, engine: _MemorySearchEngine, *, limit: int = 20) -> None:
        if limit < 1:
            raise ValueError("limit must be positive")
        self.engine = engine
        self.limit = limit

    async def search(self, scope: MemorySearchScope) -> tuple[MemoryContextItem, ...]:
        areas = cast(
            "tuple[MemoryArea, ...]",
            tuple(area for area in scope.areas if area in MEMORY_AREAS),
        )
        records = await self.engine.search(
            scope.owner_id,
            MemoryQuery(limit=self.limit, areas=areas),
            allowed_character_id=scope.allowed_character_id,
        )
        items: list[MemoryContextItem] = []
        for record in records:
            source_ids: list[str] = []
            for source in record.sources:
                ref = (
                    source.ref_id
                    or source.turn_id
                    or source.conversation_id
                    or source.message_id
                )
                if ref is not None:
                    source_ids.append(str(ref))
            if not source_ids:
                source_ids.append(str(record.id))
            items.append(
                MemoryContextItem(
                    id=str(record.id),
                    content=record.content,
                    area=record.area,
                    scope_kind=record.scope_kind,
                    character_id=record.character_id,
                    importance=record.importance,
                    pinned=record.pinned,
                    source_ids=tuple(source_ids),
                    observed_at=record.updated_at,
                )
            )
        return tuple(items)


class PersonaBindingResolver(Protocol):
    """Server lookup that binds one character to its owner's persona."""

    async def persona_for_character(
        self, owner_id: UUID, character_id: UUID
    ) -> UUID | None: ...


class EmotionEngineContextSource:
    """Read-only emotion snapshot adapter with verified character/persona binding."""

    def __init__(
        self,
        engine: EmotionEngine,
        *,
        persona_binding: PersonaBindingResolver | None = None,
    ) -> None:
        self.engine = engine
        self.persona_binding = persona_binding

    async def snapshot(self, scope: EmotionContextScope) -> EmotionContextItem | None:
        if scope.persona_id is None or self.persona_binding is None:
            return None
        try:
            bound_persona = await self.persona_binding.persona_for_character(
                scope.owner_id, scope.character_id
            )
        except Exception:  # noqa: BLE001 - binding lookup fails closed.
            return None
        if bound_persona is None or bound_persona != scope.persona_id:
            return None
        snapshot = await self.engine.snapshot(scope.persona_id)
        if snapshot is None or snapshot.persona_id != scope.persona_id:
            return None
        return EmotionContextItem(
            character_id=scope.character_id,
            persona_id=snapshot.persona_id,
            version=snapshot.version,
            emotion=snapshot.emotion.model_dump(mode="json"),
            relationship=snapshot.relationship.model_dump(mode="json"),
            expression=snapshot.expression.expression,
            source_id="emotion-snapshot",
            observed_at=snapshot.updated_at,
        )


__all__ = [
    "EmotionEngineContextSource",
    "EmotionRoleAdapter",
    "MemoryEngineContextSource",
    "MemoryRoleAdapter",
    "PersonaBindingResolver",
]
