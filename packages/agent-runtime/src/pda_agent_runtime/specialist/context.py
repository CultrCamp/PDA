"""Scoped, clipped, untrusted context assembly for specialist roles."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from pda_agent_runtime.specialist.types import (
    UNTRUSTED_CONTEXT_PREFIX,
    AssembledContext,
    ContextItem,
    ContextSection,
    EmotionContextItem,
    EmotionContextScope,
    IntakeMetadata,
    MemoryContextItem,
    MemorySearchScope,
)
from pda_agents import AgentManifestRegistry

DEFAULT_TOKEN_BUDGET = 2048


class MemoryContextSource(Protocol):
    async def search(self, scope: MemorySearchScope) -> Sequence[MemoryContextItem]: ...


class EmotionContextSource(Protocol):
    async def snapshot(
        self, scope: EmotionContextScope
    ) -> EmotionContextItem | None: ...


def estimate_tokens(text: str) -> int:
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, (len(stripped) + 3) // 4)


def _memory_allowed(
    item: MemoryContextItem,
    *,
    owner_shared_areas: tuple[str, ...],
    character_areas: tuple[str, ...],
    allowed_character_id: object,
) -> bool:
    if item.scope_kind == "owner_shared":
        return item.character_id is None and item.area in owner_shared_areas
    if item.scope_kind == "character":
        return (
            allowed_character_id is not None
            and item.character_id == allowed_character_id
            and item.area in character_areas
        )
    return False


def _format_emotion(item: EmotionContextItem) -> str:
    payload = {
        "version": item.version,
        "emotion": dict(item.emotion),
        "relationship": dict(item.relationship),
        "expression": item.expression,
    }
    return json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


class ContextAssembler:
    """Assemble only the manifest-scoped context allowed for one role step."""

    def __init__(
        self,
        *,
        registry: AgentManifestRegistry | None = None,
        memory_source: MemoryContextSource | None = None,
        emotion_source: EmotionContextSource | None = None,
        token_budget: int = DEFAULT_TOKEN_BUDGET,
        expected_persona_id: UUID | None = None,
    ) -> None:
        if token_budget < 1:
            raise ValueError("token_budget must be positive")
        self.registry = registry or AgentManifestRegistry.load_default()
        self.memory_source = memory_source
        self.emotion_source = emotion_source
        self.token_budget = token_budget
        self.expected_persona_id = expected_persona_id

    async def assemble(self, metadata: IntakeMetadata) -> AssembledContext:
        if not isinstance(metadata, IntakeMetadata):
            raise TypeError("metadata must be an IntakeMetadata")
        manifest = self.registry.get(metadata.role)

        owner_shared_areas = tuple(
            dict.fromkeys(
                area
                for scope in manifest.memory_scopes
                if scope.scope_kind == "owner_shared"
                for area in scope.areas
            )
        )
        character_scope_allowed = any(
            scope.scope_kind == "character" for scope in manifest.memory_scopes
        )
        character_areas = (
            tuple(
                dict.fromkeys(
                    area
                    for scope in manifest.memory_scopes
                    if scope.scope_kind == "character"
                    for area in scope.areas
                )
            )
            if character_scope_allowed and metadata.origin_character_id is not None
            else ()
        )
        allowed_character_id = (
            metadata.origin_character_id
            if character_scope_allowed and metadata.origin_character_id is not None
            else None
        )
        areas = tuple(dict.fromkeys((*owner_shared_areas, *character_areas)))

        memory_section = ContextSection(kind="memory")
        if self.memory_source is not None:
            scope = MemorySearchScope(
                owner_id=metadata.owner_id,
                role=metadata.role,
                allowed_character_id=allowed_character_id,
                areas=areas,
                temporary=metadata.temporary,
                owner_shared_areas=owner_shared_areas,
                character_areas=character_areas,
            )
            raw_items = tuple(await self.memory_source.search(scope))
            accepted = [
                item
                for item in raw_items
                if _memory_allowed(
                    item,
                    owner_shared_areas=owner_shared_areas,
                    character_areas=character_areas,
                    allowed_character_id=allowed_character_id,
                )
            ]
            accepted.sort(key=lambda item: (not item.pinned, -item.importance))
            kept: list[ContextItem] = []
            dropped: list[str] = []
            used = 0
            for item in accepted:
                cost = estimate_tokens(item.content)
                if used + cost <= self.token_budget:
                    used += cost
                    kept.append(
                        ContextItem(
                            content=item.content,
                            source_ids=tuple(item.source_ids),
                            area=item.area,
                            scope_kind=item.scope_kind,
                            importance=item.importance,
                            pinned=item.pinned,
                            observed_at=item.observed_at,
                            untrusted=True,
                        )
                    )
                else:
                    dropped.append(item.id)
            memory_section = ContextSection(
                kind="memory",
                items=tuple(kept),
                clipped=bool(dropped),
                dropped_items=tuple(dropped),
            )

        emotion_section = ContextSection(kind="emotion")
        if (
            metadata.persona_id is not None
            and self.expected_persona_id is not None
            and metadata.persona_id != self.expected_persona_id
        ):
            # Conflicting server-fixed and intake persona ids fail closed.
            expected_persona = None
        else:
            expected_persona = metadata.persona_id or self.expected_persona_id
        if (
            self.emotion_source is not None
            and character_scope_allowed
            and metadata.origin_character_id is not None
            and expected_persona is not None
        ):
            scope = EmotionContextScope(
                owner_id=metadata.owner_id,
                role=metadata.role,
                character_id=metadata.origin_character_id,
                persona_id=expected_persona,
                areas=character_areas,
                temporary=metadata.temporary,
            )
            snapshot = await self.emotion_source.snapshot(scope)
            # The source must verify owner/character/persona binding before
            # returning a snapshot; re-check the fixed intake identifiers here.
            if (
                snapshot is not None
                and snapshot.character_id == metadata.origin_character_id
                and snapshot.persona_id == expected_persona
            ):
                content = _format_emotion(snapshot)
                if estimate_tokens(content) <= self.token_budget:
                    emotion_section = ContextSection(
                        kind="emotion",
                        items=(
                            ContextItem(
                                content=content,
                                source_ids=(snapshot.source_id,),
                                area="emotion",
                                scope_kind="character",
                                importance=1.0,
                                pinned=True,
                                observed_at=snapshot.observed_at,
                                untrusted=True,
                            ),
                        ),
                    )
                else:
                    emotion_section = ContextSection(
                        kind="emotion",
                        clipped=True,
                        dropped_items=(snapshot.source_id,),
                    )

        return AssembledContext(
            metadata=metadata,
            memory=memory_section,
            emotion=emotion_section,
        )


__all__ = [
    "DEFAULT_TOKEN_BUDGET",
    "UNTRUSTED_CONTEXT_PREFIX",
    "ContextAssembler",
    "EmotionContextSource",
    "MemoryContextSource",
    "estimate_tokens",
]
