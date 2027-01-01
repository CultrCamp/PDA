"""Strict manifest and role input/output schemas."""

from datetime import datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from pda_agents.roles import AgentRole

PriorityName = Literal["P0", "P1", "P2", "P3", "P4", "P5", "P6"]

KNOWN_TOOL_CLASSES: frozenset[str] = frozenset(
    {
        "server_read",
        "mcp_tool",
        "widget_render",
        "specialist_dispatch",
        "user_action_proposal",
        "infrastructure_read",
        "secretary_read",
        "secretary_write",
        "research_read",
        "knowledge_proposal",
        "memory_read",
        "memory_proposal",
        "emotion_proposal",
        "proactive_read",
        "notification_proposal",
        "job_proposal",
    }
)

KNOWN_EFFECTS: frozenset[str] = frozenset(
    {
        "read",
        "proposal",
        "scoped_write",
        "notify",
        "email_send",
        "server_write",
        "email_delete",
        "payment",
    }
)


class _ManifestModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, allow_inf_nan=False
    )


def _as_tuple(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(value)
    return value


class MemoryScopeSpec(_ManifestModel):
    scope_kind: Literal["owner_shared", "character"]
    areas: tuple[str, ...] = Field(min_length=1)
    resources: tuple[str, ...] = ()

    @field_validator("areas", "resources", mode="before")
    @classmethod
    def _tuple_fields(cls, value: Any) -> Any:
        return _as_tuple(value)

    @field_validator("areas", "resources")
    @classmethod
    def _non_empty_items(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("memory scope entries must not be blank")
        return value


class RetryRules(_ManifestModel):
    max_attempts: int = Field(ge=1, le=10)
    base_delay_ms: int = Field(ge=0, le=600_000)
    max_delay_ms: int = Field(ge=0, le=3_600_000)
    jitter_ratio: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _delay_order(self) -> RetryRules:
        if self.max_delay_ms < self.base_delay_ms:
            raise ValueError("max_delay_ms must be >= base_delay_ms")
        return self


class EffectSpec(_ManifestModel):
    effect: str = Field(min_length=1)
    decision: Literal["allow", "confirm", "deny"]
    immutable: bool = False

    @field_validator("effect")
    @classmethod
    def _known_effect(cls, value: str) -> str:
        if value not in KNOWN_EFFECTS:
            raise ValueError(f"unknown effect: {value}")
        return value


class EffectPolicySpec(_ManifestModel):
    mode: Literal["read_only", "proposal_only", "scoped_write", "deterministic"]
    effects: tuple[EffectSpec, ...] = ()

    @field_validator("effects", mode="before")
    @classmethod
    def _tuple_effects(cls, value: Any) -> Any:
        return _as_tuple(value)

    @model_validator(mode="after")
    def _no_immutable_deny(self) -> EffectPolicySpec:
        if any(
            effect.immutable and effect.decision == "deny" for effect in self.effects
        ):
            raise ValueError(
                "immutable deny effects belong to server policy, not manifests"
            )
        return self


class ManifestDocument(_ManifestModel):
    role: AgentRole
    prompt_version: int = Field(ge=1)
    input_schema: str = Field(min_length=1)
    output_schema: str = Field(min_length=1)
    allowed_tool_classes: tuple[str, ...] = ()
    memory_scopes: tuple[MemoryScopeSpec, ...] = ()
    default_priority: PriorityName
    priority_overrides: dict[str, PriorityName] = Field(default_factory=dict)
    timeout_seconds: int = Field(ge=1, le=600)
    max_steps: int = Field(ge=1, le=20)
    max_tokens: int = Field(ge=1)
    max_tool_calls: int = Field(ge=0, le=64)
    effect_policy: EffectPolicySpec
    retry_rules: RetryRules
    execution_mode: Literal["llm", "deterministic"]

    @field_validator("role", mode="before")
    @classmethod
    def _role_value(cls, value: Any) -> Any:
        if isinstance(value, AgentRole):
            return value
        try:
            return AgentRole(value)
        except (TypeError, ValueError) as error:
            raise ValueError(f"unknown agent role: {value!r}") from error

    @field_validator("allowed_tool_classes", "memory_scopes", mode="before")
    @classmethod
    def _tuple_tool_classes(cls, value: Any) -> Any:
        return _as_tuple(value)

    @field_validator("allowed_tool_classes")
    @classmethod
    def _known_tool_classes(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = sorted(set(value) - KNOWN_TOOL_CLASSES)
        if unknown:
            raise ValueError(f"unknown tool classes: {', '.join(unknown)}")
        return value

    @field_validator("priority_overrides")
    @classmethod
    def _override_keys(cls, value: dict[str, PriorityName]) -> dict[str, PriorityName]:
        if any(not key.strip() for key in value):
            raise ValueError("priority override keys must not be blank")
        return value


class AgentManifest(_ManifestModel):
    role: AgentRole
    prompt_version: int
    input_schema: str
    output_schema: str
    allowed_tool_classes: tuple[str, ...]
    memory_scopes: tuple[MemoryScopeSpec, ...]
    default_priority: PriorityName
    priority_overrides: dict[str, PriorityName]
    timeout_seconds: int
    max_steps: int
    max_tokens: int
    max_tool_calls: int
    effect_policy: EffectPolicySpec
    retry_rules: RetryRules
    execution_mode: Literal["llm", "deterministic"]
    prompt_text: str
    prompt_bytes: bytes
    prompt_sha256: str

    @field_validator("role", mode="before")
    @classmethod
    def _role_value(cls, value: Any) -> Any:
        if isinstance(value, AgentRole):
            return value
        try:
            return AgentRole(value)
        except (TypeError, ValueError) as error:
            raise ValueError(f"unknown agent role: {value!r}") from error


class _RoleModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, allow_inf_nan=False
    )


class RoleInputBase(_RoleModel):
    """Shared base for strict role inputs."""


class RoleOutputBase(_RoleModel):
    """Shared base for strict role outputs."""


class InfrastructureInput(RoleInputBase):
    target: str = Field(min_length=1)
    window: str = Field(min_length=1)
    signals: list[str] = Field(default_factory=list)
    incident_ref: str | None = None


class InfrastructureFact(RoleOutputBase):
    evidence_ref: str = Field(min_length=1)
    timestamp: str = Field(min_length=1)
    description: str = Field(min_length=1)


class InfrastructureHypothesis(RoleOutputBase):
    cause: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)


class InfrastructureOutput(RoleOutputBase):
    incident_ref: str = Field(min_length=1)
    facts: list[InfrastructureFact] = Field(default_factory=list)
    hypotheses: list[InfrastructureHypothesis] = Field(default_factory=list)
    impact: str = ""
    suggested_actions: list[str] = Field(default_factory=list)
    severity_suggestion: Literal["info", "warning", "critical"] | None = None
    unanswered_questions: list[str] = Field(default_factory=list)


class SecretaryInput(RoleInputBase):
    request: str = Field(min_length=1)
    timezone: str = Field(min_length=1)
    resources: list[str] = Field(default_factory=list)


class SecretaryOutput(RoleOutputBase):
    status: Literal["completed", "needs_input", "proposed", "failed"]
    summary: str = ""
    data_summaries: list[str] = Field(default_factory=list)
    proposal: str | None = None
    action_receipt: str | None = None
    follow_up: str | None = None


class ResearchInput(RoleInputBase):
    query: str = Field(min_length=1)
    area: str = Field(min_length=1)
    freshness: str = Field(min_length=1)
    source_constraints: list[str] = Field(default_factory=list)
    budget: int = Field(default=1, ge=0)


class ResearchOutput(RoleOutputBase):
    answer_summary: str = Field(min_length=1)
    source_refs: list[str] = Field(default_factory=list)
    timestamp: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    conflicts: list[str] = Field(default_factory=list)
    knowledge_candidate: str | None = None


class MemoryInput(RoleInputBase):
    content: str = Field(min_length=1)
    origin_character_id: str = Field(min_length=1)
    scope_kind: Literal["owner_shared", "character"]
    temporary: bool = False
    retention: str = Field(default="default", min_length=1)


class MemoryCandidate(RoleOutputBase):
    op: Literal["create", "update", "delete", "skip"]
    type: str = Field(min_length=1)
    area: str = Field(min_length=1)
    scope_kind: Literal["owner_shared", "character"]
    character_id: str | None = None
    origin_character_id: str | None = None
    content: str = ""
    source_ids: list[str] = Field(default_factory=list)
    fact_kind: Literal["explicit", "inferred", "verified_external"]
    confidence: float = Field(ge=0.0, le=1.0)
    importance: float = Field(ge=0.0, le=1.0)
    existing_id: str | None = None
    expected_version: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _character_scope(self) -> MemoryCandidate:
        if self.scope_kind == "character" and not self.character_id:
            raise ValueError("character scope requires character_id")
        return self


class MemoryOutput(RoleOutputBase):
    candidates: list[MemoryCandidate]
    conflicts: list[str] = Field(default_factory=list)
    skip_reason: str | None = None


class EmotionInput(RoleInputBase):
    character_id: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    context: str = ""
    temporary: bool = False
    mode: str = Field(default="normal", min_length=1)
    snapshot_version: int = Field(default=0, ge=0)


class EmotionDeltaProposal(RoleOutputBase):
    valence: float = Field(default=0.0, ge=-1.0, le=1.0)
    arousal: float = Field(default=0.0, ge=0.0, le=1.0)
    dominance: float = Field(default=0.0, ge=0.0, le=1.0)
    energy: float = Field(default=0.0, ge=0.0, le=1.0)
    affection: float = Field(default=0.0, ge=0.0, le=1.0)
    familiarity: float = Field(default=0.0, ge=0.0, le=1.0)


class EmotionOutput(RoleOutputBase):
    delta: EmotionDeltaProposal
    expression_id: str | None = None
    motion: str | None = None
    speech_style: str | None = None
    reason_summary: str = ""


ProactiveTrigger = Literal[
    "morning_briefing",
    "evening_briefing",
    "schedule_reminder",
    "interest_update",
    "greeting",
    "suggestion",
]
ProactiveSeverity = Literal["NORMAL", "LOW", "SILENT"]
ProactiveChannel = Literal["inbox", "push"]
ProactiveDecision = Literal["send", "defer", "skip"]
ProactiveReasonCode = Literal[
    "due",
    "quiet_hours",
    "recent_activity",
    "cap_reached",
    "cooldown_active",
    "duplicate",
    "category_disabled",
    "consent_missing",
    "opt_out",
    "user_stopped",
    "low_value",
    "no_content",
    "invalid_proposal",
    "llm_fallback",
]

_PROACTIVE_FORBIDDEN_SEVERITIES: frozenset[str] = frozenset({"HIGH", "CRITICAL"})


def _normalize_proactive_severity(value: Any, *, allow_none: bool) -> Any:
    if value is None:
        if allow_none:
            return None
        return value
    if isinstance(value, str):
        if value in _PROACTIVE_FORBIDDEN_SEVERITIES:
            raise ValueError(
                f"proactive severity {value!r} is not allowed; use NORMAL, LOW, or SILENT"
            )
        if value == "info":
            return "NORMAL"
    return value


def _require_aware_iso_datetime(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("value must be an ISO 8601 datetime") from error
    if parsed.tzinfo is None:
        raise ValueError("datetime must include timezone information")
    return value


class ProactiveInput(RoleInputBase):
    trigger: ProactiveTrigger
    due_at: str = Field(min_length=1)
    quiet_hours: bool = False
    severity: ProactiveSeverity = "NORMAL"
    recent_interactions: int = Field(default=0, ge=0)
    cap_counters: dict[str, int] = Field(default_factory=dict)

    @field_validator("severity", mode="before")
    @classmethod
    def _severity_alias(cls, value: Any) -> Any:
        return _normalize_proactive_severity(value, allow_none=False)

    @field_validator("due_at")
    @classmethod
    def _aware_due_at(cls, value: str) -> str:
        return _require_aware_iso_datetime(value)

    @field_validator("cap_counters")
    @classmethod
    def _non_negative_cap_counters(cls, value: dict[str, int]) -> dict[str, int]:
        if any(counter < 0 for counter in value.values()):
            raise ValueError("cap counters must be >= 0")
        return value


class ProactiveOutput(RoleOutputBase):
    decision: ProactiveDecision
    reason_code: ProactiveReasonCode
    proposed_content: str | None = None
    severity: ProactiveSeverity | None = None
    channel: ProactiveChannel | None = None
    next_review_at: str | None = None
    candidate_job: str | None = None

    @field_validator("severity", mode="before")
    @classmethod
    def _severity_alias(cls, value: Any) -> Any:
        return _normalize_proactive_severity(value, allow_none=True)

    @field_validator("channel", mode="before")
    @classmethod
    def _channel_alias(cls, value: Any) -> Any:
        if value == "web_push":
            return "push"
        return value

    @field_validator("next_review_at")
    @classmethod
    def _aware_next_review_at(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _require_aware_iso_datetime(value)

    @model_validator(mode="after")
    def _cross_field_rules(self) -> ProactiveOutput:
        if self.decision == "send":
            if self.proposed_content is None or not self.proposed_content.strip():
                raise ValueError("send requires non-blank proposed_content")
            if self.severity is None:
                raise ValueError("send requires severity")
            if self.channel is None:
                raise ValueError("send requires channel")
            if self.next_review_at is not None:
                raise ValueError("send must not include next_review_at")
        elif self.decision == "defer":
            if self.next_review_at is None:
                raise ValueError("defer requires next_review_at")
            if self.candidate_job is not None:
                raise ValueError("defer must not include candidate_job")
        else:
            if any(
                value is not None
                for value in (
                    self.proposed_content,
                    self.severity,
                    self.channel,
                    self.next_review_at,
                    self.candidate_job,
                )
            ):
                raise ValueError("skip must not include proposal fields")
        return self


INPUT_MODELS: dict[AgentRole, type[RoleInputBase]] = {
    AgentRole.INFRASTRUCTURE: InfrastructureInput,
    AgentRole.SECRETARY: SecretaryInput,
    AgentRole.RESEARCH: ResearchInput,
    AgentRole.MEMORY: MemoryInput,
    AgentRole.EMOTION: EmotionInput,
    AgentRole.PROACTIVE: ProactiveInput,
}

OUTPUT_MODELS: dict[AgentRole, type[RoleOutputBase]] = {
    AgentRole.INFRASTRUCTURE: InfrastructureOutput,
    AgentRole.SECRETARY: SecretaryOutput,
    AgentRole.RESEARCH: ResearchOutput,
    AgentRole.MEMORY: MemoryOutput,
    AgentRole.EMOTION: EmotionOutput,
    AgentRole.PROACTIVE: ProactiveOutput,
}


class RoleOutputInvalid(Exception):
    code = "ROLE_OUTPUT_INVALID"

    def __init__(self, role: AgentRole, message: str) -> None:
        super().__init__(message)
        self.role = role


def validate_role_output(role: AgentRole | str, raw_text: str) -> RoleOutputBase:
    from pda_agents.roles import coerce_role

    resolved = coerce_role(role)
    model = OUTPUT_MODELS.get(resolved)
    if model is None:
        raise RoleOutputInvalid(
            resolved, f"role {resolved.value} has no strict output schema"
        )
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise RoleOutputInvalid(resolved, "role output must be a JSON object")
    try:
        return model.model_validate_json(raw_text)
    except ValidationError as error:
        raise RoleOutputInvalid(
            resolved, f"invalid {resolved.value} output: {error.error_count()} errors"
        ) from error
    except ValueError as error:
        raise RoleOutputInvalid(
            resolved, f"invalid {resolved.value} output JSON"
        ) from error
