"""Typed memory, personality and neutral calibration contracts (FR-03/10/22)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

MemoryLayer = Literal["core", "working", "recent", "long_term", "archive"]
MemoryType = Literal[
    "short_term", "episodic", "semantic", "procedural", "relational", "self"
]
MemoryScope = Literal["owner_shared", "character"]
MemoryArea = Literal["personal", "knowledge", "infrastructure", "external", "self"]
FactKind = Literal["explicit", "inferred", "verified_external"]
MemoryStatus = Literal["active", "pending_review", "archived", "merged", "deleted"]
MemoryActor = Literal[
    "user", "memory_role", "experience", "neutral_calibration", "system"
]
SourceKind = Literal["conversation", "document", "external", "manual", "system"]
LinkKind = Literal["contradicts", "merges", "supersedes", "related"]
MemoryOp = Literal["create", "update", "merge", "contradict", "delete", "pin"]
PersonalityEditor = Literal["user", "experience", "neutral_calibration"]
BaseEditor = Literal["initial", "user", "neutral_calibration"]

MEMORY_LAYERS: tuple[str, ...] = (
    "core",
    "working",
    "recent",
    "long_term",
    "archive",
)
MEMORY_TYPES: tuple[str, ...] = (
    "short_term",
    "episodic",
    "semantic",
    "procedural",
    "relational",
    "self",
)
MEMORY_AREAS: tuple[str, ...] = (
    "personal",
    "knowledge",
    "infrastructure",
    "external",
    "self",
)
FACT_KINDS: tuple[str, ...] = ("explicit", "inferred", "verified_external")
MEMORY_STATUSES: tuple[str, ...] = (
    "active",
    "pending_review",
    "archived",
    "merged",
    "deleted",
)

type ShortLabel = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
]
type ToneTag = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class MemoryConflict(Exception):
    """An optimistic version or lifecycle precondition failed."""


class MemoryMissing(Exception):
    """The requested memory or scope does not exist for the owner."""


class MemoryUnavailable(Exception):
    """Memory persistence is unavailable."""


class PersonalityConflict(Exception):
    """A personality history or calibration mutation conflicts with stored state."""


class PersonalityUnavailable(Exception):
    """Personality persistence is unavailable."""


class MemorySource(_Model):
    source_kind: SourceKind
    source_character_id: UUID | None = None
    conversation_id: UUID | None = None
    turn_id: UUID | None = None
    message_id: UUID | None = None
    ref_id: UUID | None = None
    source_time: datetime | None = None
    citation_label: str = Field(default="", max_length=200)
    source_deleted: bool = False


class MemoryProposal(_Model):
    """Typed Memory role output; domain service re-validates owner/scope/version."""

    op: MemoryOp = "create"
    type: MemoryType
    area: MemoryArea
    layer: MemoryLayer = "long_term"
    scope_kind: MemoryScope
    character_id: UUID | None = None
    origin_character_id: UUID | None = None
    content: str = Field(default="", max_length=4000)
    sources: tuple[MemorySource, ...] = ()
    fact_kind: FactKind = "explicit"
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    pinned: bool = False
    existing_id: UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if self.op in {"create", "update", "merge", "contradict"}:
            if not self.content.strip():
                raise ValueError("content is required for this operation")
            if not self.sources:
                raise ValueError("at least one evidence source is required")
        if self.op in {"update", "merge", "contradict", "delete", "pin"}:
            if self.existing_id is None:
                raise ValueError("existing_id is required for this operation")
            if self.expected_version is None:
                raise ValueError("expected_version is required for this operation")
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to < self.valid_from
        ):
            raise ValueError("valid_to must not precede valid_from")
        return self


@dataclass(frozen=True, slots=True)
class MemoryLimits:
    review_confidence: float = 0.6
    skip_confidence: float = 0.3
    default_limit: int = 50
    max_limit: int = 200

    def __post_init__(self) -> None:
        if not 0.0 <= self.skip_confidence <= self.review_confidence <= 1.0:
            raise ValueError(
                "confidence thresholds must satisfy 0 <= skip <= review <= 1"
            )
        if self.default_limit < 1 or self.max_limit < self.default_limit:
            raise ValueError("invalid memory list limits")


@dataclass(frozen=True)
class MemoryAccessScope:
    character_id: UUID | None
    scope_kind: MemoryScope | None = None

    def allows(self, record: MemoryRecord) -> bool:
        if record.scope_kind == "owner_shared":
            return self.scope_kind != "character"
        return (
            self.scope_kind != "owner_shared"
            and record.character_id == self.character_id
        )


class MemoryRecord(_Model):
    id: UUID
    owner_id: UUID
    scope_kind: MemoryScope
    character_id: UUID | None = None
    area: MemoryArea
    type: MemoryType
    layer: MemoryLayer
    content: str
    fact_kind: FactKind
    confidence: float = Field(ge=0.0, le=1.0)
    importance: float = Field(ge=0.0, le=1.0)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    pinned: bool = False
    status: MemoryStatus
    version: int = Field(ge=1)
    current_revision_id: UUID
    sources: tuple[MemorySource, ...] = ()
    last_accessed: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if self.scope_kind == "owner_shared" and self.character_id is not None:
            raise ValueError("owner_shared memory must not have a character_id")
        if self.scope_kind == "character" and self.character_id is None:
            raise ValueError("character memory requires character_id")
        return self


class MemoryRevision(_Model):
    id: UUID
    memory_id: UUID
    parent_id: UUID | None = None
    content: str
    fact_kind: FactKind
    confidence: float = Field(ge=0.0, le=1.0)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    reason: str = Field(default="", max_length=500)
    actor: MemoryActor
    sources: tuple[MemorySource, ...] = ()
    created_at: datetime


class MemoryLink(_Model):
    id: UUID
    from_memory_id: UUID
    to_memory_id: UUID
    kind: LinkKind
    created_at: datetime


class MemoryTombstone(_Model):
    entity_type: Literal["memory"] = "memory"
    entity_id: UUID
    deleted_at: datetime
    scope: MemoryScope
    version: int = Field(ge=1)
    propagation_state: Literal["pending", "propagated"] = "pending"


class MemoryDeletionEvent(_Model):
    """Deletion propagation record written to the durable outbox."""

    event_id: UUID
    owner_id: UUID
    topic: Literal["memory.deleted"] = "memory.deleted"
    entity_type: Literal["memory"] = "memory"
    entity_id: UUID
    version: int = Field(ge=1)
    scope_kind: MemoryScope
    character_id: UUID | None = None
    created_at: datetime


class MemoryOutcome(_Model):
    applied: bool
    kind: Literal[
        "created",
        "updated",
        "merged",
        "contradicts",
        "deleted",
        "pinned",
        "pending_review",
        "skipped",
        "duplicate",
    ]
    memory: MemoryRecord | None = None
    reason: str | None = None
    links: tuple[MemoryLink, ...] = ()
    conflicts: tuple[UUID, ...] = ()


class MemoryQuery(_Model):
    query: str | None = Field(default=None, max_length=500)
    layers: tuple[MemoryLayer, ...] = ()
    types: tuple[MemoryType, ...] = ()
    areas: tuple[MemoryArea, ...] = ()
    scope_kind: MemoryScope | None = None
    pinned: bool | None = None
    statuses: tuple[MemoryStatus, ...] = ("active",)
    include_shared: bool = True
    include_expired: bool = False
    valid_at: datetime | None = None
    limit: int = Field(default=50, ge=1, le=200)


class MemoryExport(_Model):
    exported_at: datetime
    memories: tuple[MemoryRecord, ...] = ()
    revisions: tuple[MemoryRevision, ...] = ()
    links: tuple[MemoryLink, ...] = ()
    tombstones: tuple[MemoryTombstone, ...] = ()


# --- Personality mutable traits and neutral calibration -------------------


class RelationshipExpression(_Model):
    warmth: float = Field(default=0.5, ge=0.0, le=1.0)
    playfulness: float = Field(default=0.3, ge=0.0, le=1.0)
    formality: float = Field(default=0.5, ge=0.0, le=1.0)


class RelationshipDelta(_Model):
    warmth: float = Field(default=0.0, ge=-0.2, le=0.2)
    playfulness: float = Field(default=0.0, ge=-0.2, le=0.2)
    formality: float = Field(default=0.0, ge=-0.2, le=0.2)


class PersonalityTraits(_Model):
    tone_tags: tuple[ToneTag, ...] = Field(default=(), max_length=6)
    tastes: tuple[ShortLabel, ...] = Field(default=(), max_length=12)
    habits: tuple[ShortLabel, ...] = Field(default=(), max_length=12)
    relationship: RelationshipExpression = Field(default_factory=RelationshipExpression)

    @model_validator(mode="after")
    def unique_items(self) -> Self:
        for name in ("tone_tags", "tastes", "habits"):
            items = [item.casefold() for item in getattr(self, name)]
            if len(items) != len(set(items)):
                raise ValueError(f"{name} must not contain duplicates")
        return self


class PersonalityState(_Model):
    persona_id: UUID
    version: int = Field(ge=1)
    traits: PersonalityTraits
    updated_at: datetime
    window_started_at: datetime | None = None
    window_delta: RelationshipDelta = Field(default_factory=RelationshipDelta)


class PersonalityVersion(_Model):
    persona_id: UUID
    version: int = Field(ge=1)
    parent_version: int | None = None
    traits: PersonalityTraits
    editor: PersonalityEditor
    reason: str = Field(default="", max_length=500)
    source_event_id: UUID | None = None
    created_at: datetime


class PersonalityProposal(_Model):
    """Bounded mutable-trait proposal derived from a completed non-temporary conversation."""

    tone_tags_add: tuple[ToneTag, ...] = Field(default=(), max_length=1)
    tone_tags_remove: tuple[ToneTag, ...] = Field(default=(), max_length=1)
    tastes_add: tuple[ShortLabel, ...] = Field(default=(), max_length=1)
    tastes_remove: tuple[ShortLabel, ...] = Field(default=(), max_length=1)
    habits_add: tuple[ShortLabel, ...] = Field(default=(), max_length=1)
    habits_remove: tuple[ShortLabel, ...] = Field(default=(), max_length=1)
    relationship_delta: RelationshipDelta = Field(default_factory=RelationshipDelta)
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def disjoint_add_remove(self) -> Self:
        for prefix in ("tone_tags", "tastes", "habits"):
            added = {item.casefold() for item in getattr(self, f"{prefix}_add")}
            removed = {item.casefold() for item in getattr(self, f"{prefix}_remove")}
            if added & removed:
                raise ValueError(f"{prefix} cannot be added and removed together")
        return self


@dataclass(frozen=True, slots=True)
class PersonalityLimits:
    max_relationship_step: dict[str, float] = field(
        default_factory=lambda: {
            "warmth": 0.08,
            "playfulness": 0.08,
            "formality": 0.08,
        }
    )
    window_seconds: float = 600.0
    window_max: dict[str, float] = field(
        default_factory=lambda: {
            "warmth": 0.15,
            "playfulness": 0.15,
            "formality": 0.15,
        }
    )
    max_tags: int = 6
    max_items: int = 12

    def __post_init__(self) -> None:
        if any(value < 0 for value in self.max_relationship_step.values()):
            raise ValueError("max relationship step must be non-negative")
        if self.window_seconds <= 0:
            raise ValueError("window seconds must be positive")
        if any(value < 0 for value in self.window_max.values()):
            raise ValueError("window max must be non-negative")
        if self.max_tags < 1 or self.max_items < 1:
            raise ValueError("personality item limits must be positive")


class PersonalityExperienceContext(_Model):
    turn_id: UUID
    conversation_id: UUID
    user_text: str = Field(default="", max_length=8000)
    assistant_text: str = Field(default="", max_length=16000)
    status: Literal["completed", "failed", "cancelled"] = "completed"
    temporary: bool = False
    context: Literal["general", "work"] = "general"


class PersonalityOutcome(_Model):
    applied: bool
    reason: Literal[
        "applied",
        "duplicate",
        "no_change",
        "not_eligible",
        "clamped",
    ]
    state: PersonalityState


class CalibrationEmotionDelta(_Model):
    valence: float = Field(default=0.0, ge=-1.0, le=1.0)
    arousal: float = Field(default=0.0, ge=-1.0, le=1.0)
    dominance: float = Field(default=0.0, ge=-1.0, le=1.0)
    energy: float = Field(default=0.0, ge=-1.0, le=1.0)
    affection: float = Field(default=0.0, ge=-1.0, le=1.0)
    familiarity: float = Field(default=0.0, ge=-1.0, le=1.0)


class NeutralCalibrationProposal(_Model):
    """Validated result of the neutral-context correction call."""

    tone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    system_prompt: str = Field(default="", max_length=16000)
    emotion: CalibrationEmotionDelta = Field(default_factory=CalibrationEmotionDelta)
    reason: str = Field(default="", max_length=200)


class NeutralCalibrationRequest(_Model):
    expected_version: int = Field(ge=1)
    tone: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    system_prompt: str = Field(default="", max_length=16000)


class BasePersonalityVersion(_Model):
    persona_id: UUID
    version: int = Field(ge=1)
    parent_version: int | None = None
    tone: str
    system_prompt: str = ""
    editor: BaseEditor
    reason: str = Field(default="", max_length=500)
    character_version: int | None = None
    created_at: datetime


class NeutralCalibrationRecord(_Model):
    id: UUID
    owner_id: UUID
    character_id: UUID
    idempotency_key: UUID
    status: Literal["running", "succeeded", "failed"]
    expected_version: int
    input_tone: str
    input_system_prompt: str
    proposed_tone: str | None = None
    proposed_system_prompt: str | None = None
    applied_character_version: int | None = None
    applied_base_version: int | None = None
    emotion_event_id: UUID | None = None
    error_code: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


KnowledgeArea = MemoryArea
KnowledgeScope = MemoryScope
KnowledgeConflictKind = Literal["contradicts", "supersedes", "merges", "related"]
ConflictResolutionState = Literal["open", "resolved", "dismissed"]
EmbeddingSpaceState = Literal["building", "ready", "active", "failed", "retired"]
TargetKind = Literal["host", "service", "container", "database", "network", "endpoint"]
DependencyKind = Literal["depends_on", "routes_to", "backs_up", "monitors", "hosted_on"]
DeletionEntityType = Literal[
    "memory",
    "conversation",
    "message",
    "character",
    "knowledge_document",
    "knowledge_chunk",
    "target",
]


class KnowledgeAccessDenied(Exception):
    """The requested knowledge is outside the authorized scope."""


class KnowledgeConflict(Exception):
    """A concurrent operation or lifecycle precondition prevented the change."""


class KnowledgeMissing(Exception):
    """The requested entity does not exist for the owner."""


class KnowledgeUnavailable(Exception):
    """Knowledge storage or retrieval is unavailable."""


class KnowledgeValidationError(ValueError):
    """The requested knowledge change violates a domain invariant."""


class TemporaryConversationForbidden(KnowledgeAccessDenied):
    """Temporary conversation content cannot be persisted."""


class EmbeddingSpaceSwitchError(KnowledgeConflict):
    """The replacement index cannot become active."""


class EmbeddingSpacePendingChunks(EmbeddingSpaceSwitchError):
    pass
