"""Unified AI Provider source registry, multi-capability bindings, write-only secrets, audit, and usage ledger."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    field_validator,
    model_validator,
)
from sqlalchemy import Float, any_, delete, func, literal, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_persistence.db import (
    constraint_name,
    is_unique_violation,
    session_scope,
)
from pda_persistence.schema import (
    provider,
    provider_audit,
    secret_ref,
    usage_ledger,
    usage_policy,
)
from pda_persistence.settings import ChatCipher
from pda_request_queue import QueueConfig

type AICapability = Literal["llm", "stt", "tts", "embedding", "vision"]
type DecisionProviderCapability = Literal["decision"]
type ProviderCapability = AICapability | DecisionProviderCapability
type DecisionAdapterType = Literal["rest_decisions_v1", "typesafe_systemone_v1"]
type ProviderAdapterType = (
    Literal["openai_compatible", "typecast"] | DecisionAdapterType
)
type LimitMode = Literal["unlimited", "soft", "hard"]
type UsageMetric = Literal["requests", "tokens", "cost", "audio_seconds"]
type UsageWindow = Literal["day", "month"]
type TestStatus = Literal["untested", "ok", "error", "unsupported"]

ALL_AI_CAPABILITIES: tuple[AICapability, ...] = (
    "llm",
    "stt",
    "tts",
    "embedding",
    "vision",
)
ALL_PROVIDER_CAPABILITIES: tuple[ProviderCapability, ...] = (
    *ALL_AI_CAPABILITIES,
    "decision",
)
IMPLEMENTED_CAPABILITIES: tuple[AICapability, ...] = ("llm", "stt", "tts", "embedding")
DECISION_ADAPTER_TYPES: tuple[DecisionAdapterType, ...] = (
    "rest_decisions_v1",
    "typesafe_systemone_v1",
)


def is_decision_adapter_type(adapter_type: str) -> bool:
    return adapter_type in DECISION_ADAPTER_TYPES


class ProviderInvalidInput(ValueError):
    """The provider request is structurally valid but violates provider rules."""


class ProviderNotFound(LookupError):
    """The requested provider source does not exist for this owner."""


class ProviderConflict(RuntimeError):
    """A provider key or personal key-scope uniqueness constraint failed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ProviderUnavailable(RuntimeError):
    """The provider persistence layer is temporarily unavailable."""


def normalize_capabilities(
    capabilities: list[ProviderCapability] | tuple[ProviderCapability, ...],
) -> list[ProviderCapability]:
    ordered: list[ProviderCapability] = []
    for cap in ALL_PROVIDER_CAPABILITIES:
        if cap in capabilities:
            ordered.append(cap)
    if not ordered:
        raise ValueError("At least one provider capability is required")
    return ordered


def primary_capability(capabilities: list[ProviderCapability]) -> ProviderCapability:
    return "llm" if "llm" in capabilities else capabilities[0]


def normalize_capability_models(
    models: dict[ProviderCapability, str],
    allowed: list[ProviderCapability],
) -> dict[ProviderCapability, str]:
    allowed_set = set(allowed)
    cleaned: dict[ProviderCapability, str] = {}
    for cap, model in models.items():
        if cap in allowed_set and model.strip():
            cleaned[cap] = model.strip()
    return cleaned


class ProviderCapabilitySettings(BaseModel):
    """Manual request settings, separate from connectivity test observations."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    supports_streaming: bool = True
    supports_usage_reporting: bool = True
    supports_remote_cancel: Literal[False] = False

    def patched(self, patch: ProviderCapabilitySettings) -> ProviderCapabilitySettings:
        """Apply explicitly supplied fields; omitted flags retain their current values."""
        return self.model_copy(update=patch.model_dump(exclude_unset=True))


class ProviderCapabilityView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    settings: ProviderCapabilitySettings = Field(
        default_factory=ProviderCapabilitySettings
    )
    text_models: list[str] = Field(default_factory=list)
    voices: list[str] = Field(default_factory=list)
    supports_streaming: bool = False
    supports_remote_cancel: bool = False
    supports_usage_reporting: bool = False
    last_tested_at: datetime | None = None
    last_test_status: TestStatus = "untested"
    last_test_error_code: str | None = None
    last_test_latency_ms: int | None = None


class UsagePolicyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    mode: LimitMode = "unlimited"
    metric: UsageMetric = "requests"
    window: UsageWindow = "day"
    threshold: float | None = Field(default=None, ge=0)
    cost_per_1k_input_tokens: float | None = Field(default=None, ge=0)
    cost_per_1k_output_tokens: float | None = Field(default=None, ge=0)
    currency: str = Field(default="USD", min_length=1, max_length=8)
    version: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _validate_threshold(self) -> UsagePolicyConfig:
        if self.mode == "unlimited" and self.threshold is not None:
            raise ValueError("Unlimited mode must not set a threshold")
        if self.mode != "unlimited" and self.threshold is None:
            raise ValueError("Soft and hard limit modes require a threshold")
        return self


class STTSpeechOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    language: str | None = Field(
        default="ko",
        max_length=32,
        pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$",
    )


class ProviderSpeechOptions(BaseModel):
    """Provider-level speech options. TTS voice/style belong to the character."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1] = 1
    stt: STTSpeechOptions | None = None


def _validated_speech_options(value: ProviderSpeechOptions) -> ProviderSpeechOptions:
    """Re-validate write-side speech options so store paths share read validation."""
    return ProviderSpeechOptions.model_validate(value.model_dump())


_DEFAULT_QUEUE = QueueConfig()


class ProviderQueueSettings(BaseModel):
    """Local request queue limits for a registered AI provider source."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )

    concurrency: int = Field(default=_DEFAULT_QUEUE.concurrency, ge=1)
    buffer_size: int = Field(default=_DEFAULT_QUEUE.buffer_size, ge=0)

    def to_config(self) -> QueueConfig:
        return QueueConfig(concurrency=self.concurrency, buffer_size=self.buffer_size)

    def patched(self, patch: ProviderQueueSettings) -> ProviderQueueSettings:
        return ProviderQueueSettings.model_validate(
            self.model_dump() | patch.model_dump(exclude_unset=True)
        )


class DecisionProviderOptions(BaseModel):
    """Registration settings for a decision model provider (ADR-022)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str = Field(default="", max_length=256)
    health_path: str | None = Field(default=None, max_length=256)
    evaluate_mode: Literal["evaluate", "record"] = "evaluate"
    auth_type: Literal["none", "bearer_token", "service_token", "mtls"] = "bearer_token"
    ca_cert_path: str | None = Field(default=None, max_length=512)
    client_cert_path: str | None = Field(default=None, max_length=512)
    client_key_path: str | None = Field(default=None, max_length=512)
    fallback_strategy: Literal["default_outcome", "secondary_provider", "fail_fast"] = (
        "default_outcome"
    )
    default_outcome: Literal[
        "ALLOW", "BLOCK", "QUARANTINE", "MANUAL_REVIEW", "APPROVE", "DENY"
    ] = "MANUAL_REVIEW"
    secondary_provider_key: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[a-zA-Z0-9._-]+$",
    )
    shadow_provider_key: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[a-zA-Z0-9._-]+$",
    )
    pii_features: list[str] = Field(default_factory=list, max_length=64)
    model_routes: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        if not value:
            return value
        if not value.startswith("/") or any(ch in value for ch in "?# \t\r\n"):
            raise ValueError("decision provider path must be an absolute URL path")
        return value

    @field_validator("health_path")
    @classmethod
    def _validate_health_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if (
            not cleaned.startswith("/")
            or any(ch in cleaned for ch in "?#")
            or any(ch.isspace() for ch in cleaned)
        ):
            raise ValueError(
                "decision provider health_path must be an absolute URL path"
            )
        return cleaned

    @field_validator("ca_cert_path", "client_cert_path", "client_key_path")
    @classmethod
    def _normalize_optional_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("pii_features", "model_routes")
    @classmethod
    def _validate_string_list(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("list entries must be non-empty strings")
        if any(len(item) > 128 for item in cleaned):
            raise ValueError("list entries must be at most 128 characters")
        return list(dict.fromkeys(cleaned))

    @model_validator(mode="after")
    def _validate_fallback(self) -> DecisionProviderOptions:
        if self.fallback_strategy == "secondary_provider" and not (
            self.secondary_provider_key and self.secondary_provider_key.strip()
        ):
            raise ValueError(
                "secondary_provider fallback requires secondary_provider_key"
            )
        if self.auth_type == "mtls" and not (
            self.client_cert_path and self.client_key_path
        ):
            raise ValueError("mtls auth requires client_cert_path and client_key_path")
        return self


def default_decision_options(
    adapter_type: ProviderAdapterType,
) -> DecisionProviderOptions:
    if adapter_type == "typesafe_systemone_v1":
        return DecisionProviderOptions(path="/typesafe/v1/systemone")
    return DecisionProviderOptions(path="/v1/decisions")


def resolve_decision_options(
    adapter_type: ProviderAdapterType,
    options: DecisionProviderOptions | None,
) -> DecisionProviderOptions:
    base = default_decision_options(adapter_type)
    if options is None:
        return base
    data = options.model_dump()
    if not data["path"]:
        data["path"] = base.path
    return DecisionProviderOptions.model_validate(data)


class ProviderView(BaseModel):
    """Public provider source DTO; never includes plaintext secrets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    provider_key: str
    adapter_type: ProviderAdapterType
    endpoint: str
    capabilities: list[ProviderCapability]
    capability_models: dict[ProviderCapability, str]
    secret_ref: str | None
    has_secret: bool
    secret_rotated_at: datetime | None
    max_concurrent_requests: Literal[1] = 1
    timeout_seconds: PositiveFloat
    is_default: bool
    enabled: bool
    allow_fallback: bool
    fallback_order: int
    capability: ProviderCapabilityView
    usage_policy: UsagePolicyConfig
    speech_options: ProviderSpeechOptions = Field(default_factory=ProviderSpeechOptions)
    queue: ProviderQueueSettings = Field(default_factory=ProviderQueueSettings)
    decision_options: DecisionProviderOptions | None = None
    policy_version: int
    created_at: datetime
    updated_at: datetime


class UsageLedgerEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    provider_id: UUID
    provider_key: str
    request_id: UUID
    model: str
    outcome: str
    error_code: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    measured: bool
    latency_ms: int
    ttft_ms: int | None
    estimated_cost: float | None
    currency: str
    soft_limit_warning: bool
    occurred_at: datetime
    pricing_version: int | None = None
    unit: Literal["tokens", "audio_seconds"] = "tokens"
    audio_seconds: float | None = None
    period_utc: date | None = None


class UsageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    total_requests: int = 0
    succeeded_count: int = 0
    failed_count: int = 0
    rate_limited_count: int = 0
    timeout_count: int = 0
    quota_blocked_count: int = 0
    measured_tokens: int = 0
    estimated_tokens: int = 0
    measured_audio_seconds: float = 0.0
    estimated_audio_seconds: float = 0.0
    estimated_cost: float = 0.0
    currency: str = "USD"
    pricing_versions: list[int] = Field(default_factory=list)
    recent: list[UsageLedgerEntry] = Field(default_factory=list)
    next_cursor: datetime | None = None


class SlotStatusView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_id: UUID
    lifecycle_state: Literal["idle", "active", "unknown", "uninitialized"]
    request_id: UUID | None = None
    owner_epoch: int = 0
    unknown_reason: str | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None


class ProviderAuditEvent(BaseModel):
    """Append-only sanitized audit record (SECURITY.md §7)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    event_id: UUID
    occurred_at: datetime
    actor_id: UUID
    provider_id: UUID | None
    action: str
    outcome: str
    error_code: str | None = None
    trace_id: UUID
    metadata: dict[str, str | int | bool | None] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProviderCreateRecord:
    provider_key: str
    adapter_type: ProviderAdapterType
    endpoint: str
    capabilities: list[ProviderCapability]
    capability_models: dict[ProviderCapability, str]
    api_key: str | None
    key_scope_hash: str | None
    timeout_seconds: float
    is_default: bool
    enabled: bool
    allow_fallback: bool
    fallback_order: int
    usage_policy: UsagePolicyConfig
    speech_options: ProviderSpeechOptions = field(default_factory=ProviderSpeechOptions)
    queue: ProviderQueueSettings = field(default_factory=ProviderQueueSettings)
    decision_options: DecisionProviderOptions | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "speech_options", _validated_speech_options(self.speech_options)
        )
        object.__setattr__(
            self, "queue", ProviderQueueSettings.model_validate(self.queue)
        )
        if self.decision_options is not None:
            object.__setattr__(
                self,
                "decision_options",
                DecisionProviderOptions.model_validate(self.decision_options),
            )


@dataclass(frozen=True, slots=True)
class ProviderUpdateRecord:
    capability_settings: ProviderCapabilitySettings | None = None
    endpoint: str | None = None
    capabilities: list[ProviderCapability] | None = None
    capability_models: dict[ProviderCapability, str] | None = None
    api_key: str | None = None
    clear_secret: bool = False
    key_scope_hash: str | None = None
    update_key_scope_hash: bool = False
    timeout_seconds: float | None = None
    is_default: bool | None = None
    enabled: bool | None = None
    allow_fallback: bool | None = None
    fallback_order: int | None = None
    speech_options: ProviderSpeechOptions | None = None
    usage_policy: UsagePolicyConfig | None = None
    queue: ProviderQueueSettings | None = None
    decision_options: DecisionProviderOptions | None = None

    def __post_init__(self) -> None:
        if self.speech_options is not None:
            object.__setattr__(
                self, "speech_options", _validated_speech_options(self.speech_options)
            )
        if self.queue is not None:
            object.__setattr__(
                self, "queue", ProviderQueueSettings.model_validate(self.queue)
            )
        if self.decision_options is not None:
            object.__setattr__(
                self,
                "decision_options",
                DecisionProviderOptions.model_validate(self.decision_options),
            )


class UsageRecordLike(Protocol):
    @property
    def provider_id(self) -> UUID: ...
    @property
    def provider_key(self) -> str: ...
    @property
    def request_id(self) -> UUID: ...
    @property
    def model(self) -> str: ...
    @property
    def outcome(self) -> str: ...
    @property
    def error_code(self) -> str | None: ...
    @property
    def prompt_tokens(self) -> int: ...
    @property
    def completion_tokens(self) -> int: ...
    @property
    def total_tokens(self) -> int: ...
    @property
    def measured(self) -> bool: ...
    @property
    def latency_ms(self) -> int: ...
    @property
    def ttft_ms(self) -> int | None: ...
    @property
    def estimated_cost(self) -> float | None: ...
    @property
    def currency(self) -> str: ...
    @property
    def soft_limit_warning(self) -> bool: ...
    @property
    def occurred_at(self) -> datetime: ...
    @property
    def pricing_version(self) -> int | None: ...
    @property
    def unit(self) -> Literal["tokens", "audio_seconds"]: ...
    @property
    def audio_seconds(self) -> float | None: ...


class ProviderRepository(Protocol):
    async def list_providers(self, owner_id: UUID) -> list[ProviderView]: ...

    async def get_provider(self, owner_id: UUID, provider_id: UUID) -> ProviderView: ...

    async def create_provider(
        self, owner_id: UUID, record: ProviderCreateRecord
    ) -> ProviderView: ...

    async def update_provider(
        self, owner_id: UUID, provider_id: UUID, record: ProviderUpdateRecord
    ) -> ProviderView: ...

    async def delete_provider(self, owner_id: UUID, provider_id: UUID) -> None: ...

    async def update_capability(
        self, owner_id: UUID, provider_id: UUID, capability: ProviderCapabilityView
    ) -> ProviderView: ...

    async def read_secret(self, owner_id: UUID, provider_id: UUID) -> str | None: ...

    async def record_usage(
        self, owner_id: UUID, record: UsageRecordLike
    ) -> UsageLedgerEntry: ...

    async def windowed_usage(
        self,
        owner_id: UUID,
        provider_id: UUID,
        *,
        metric: UsageMetric,
        window: UsageWindow,
    ) -> float: ...

    async def usage_summary(
        self,
        owner_id: UUID,
        *,
        provider_id: UUID | None = None,
        before: datetime | None = None,
        limit: int = 50,
    ) -> UsageSummary: ...

    async def append_audit(self, owner_id: UUID, event: ProviderAuditEvent) -> None: ...

    async def list_audit(
        self, owner_id: UUID, *, limit: int = 50
    ) -> list[ProviderAuditEvent]: ...


def _secret_binding(owner_id: UUID, logical_ref: str) -> bytes:
    return f"provider-secret:{owner_id}:{logical_ref}".encode()


def _window_start_utc(window: UsageWindow, now: datetime | None = None) -> datetime:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    if window == "day":
        return current.replace(hour=0, minute=0, second=0, microsecond=0)
    return current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _period_utc(occurred_at: datetime) -> date:
    current = (
        occurred_at.replace(tzinfo=UTC)
        if occurred_at.tzinfo is None
        else occurred_at.astimezone(UTC)
    )
    return current.date()


def _summarize_usage(
    entries: list[UsageLedgerEntry],
    *,
    before: datetime | None,
    limit: int,
) -> UsageSummary:
    total = len(entries)
    succeeded = sum(1 for e in entries if e.outcome == "succeeded")
    rate_limited = sum(1 for e in entries if e.outcome == "rate_limited")
    timeouts = sum(1 for e in entries if e.outcome == "timeout")
    quota_blocked = sum(1 for e in entries if e.outcome == "quota_blocked")
    failed = sum(
        1
        for e in entries
        if e.outcome
        not in ("succeeded", "cancelled", "rate_limited", "timeout", "quota_blocked")
    )
    measured_tokens = sum(e.total_tokens for e in entries if e.measured)
    estimated_tokens = sum(e.total_tokens for e in entries if not e.measured)
    measured_audio_seconds = round(
        sum(
            e.audio_seconds or 0.0
            for e in entries
            if e.measured and e.audio_seconds is not None
        ),
        6,
    )
    estimated_audio_seconds = round(
        sum(
            e.audio_seconds or 0.0
            for e in entries
            if not e.measured and e.audio_seconds is not None
        ),
        6,
    )
    estimated_cost = round(sum(e.estimated_cost or 0.0 for e in entries), 6)
    currency = entries[0].currency if entries else "USD"
    pricing_versions = sorted(
        {e.pricing_version for e in entries if e.pricing_version is not None}
    )
    filtered = (
        [e for e in entries if e.occurred_at < before]
        if before is not None
        else entries
    )
    page = filtered[:limit]
    next_cursor = page[-1].occurred_at if len(filtered) > limit and page else None
    return UsageSummary(
        total_requests=total,
        succeeded_count=succeeded,
        failed_count=failed,
        rate_limited_count=rate_limited,
        timeout_count=timeouts,
        quota_blocked_count=quota_blocked,
        measured_tokens=measured_tokens,
        estimated_tokens=estimated_tokens,
        measured_audio_seconds=measured_audio_seconds,
        estimated_audio_seconds=estimated_audio_seconds,
        estimated_cost=estimated_cost,
        currency=currency,
        pricing_versions=pricing_versions,
        recent=page,
        next_cursor=next_cursor,
    )


def _json_object(raw: Any) -> dict[str, Any]:
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise TypeError("Expected a provider JSON object")
    return dict(parsed)


def _pack_capability_models(
    models: dict[ProviderCapability, str],
    *,
    settings: ProviderCapabilitySettings | None = None,
    queue: ProviderQueueSettings | None = None,
    decision: DecisionProviderOptions | None = None,
    existing: Any = None,
) -> dict[str, Any]:
    # The v1 model envelope allows extension keys; legacy readers read only models.
    envelope = _json_object(existing)
    envelope.update(schema_version=1, models=models)
    if settings is not None:
        envelope["settings"] = settings.model_dump()
    if queue is not None:
        envelope["queue"] = queue.model_dump()
    if decision is not None:
        envelope["decision"] = decision.model_dump()
    return envelope


def _pack_capability_settings(
    raw_models: Any, settings: ProviderCapabilitySettings
) -> dict[str, Any]:
    envelope = _json_object(raw_models)
    envelope["settings"] = settings.model_dump()
    return envelope


def _stored_capability(raw_capability: Any, raw_models: Any) -> ProviderCapabilityView:
    probe = _json_object(raw_capability)
    legacy_settings = probe.pop("settings", {})
    envelope = _json_object(raw_models)
    probe["settings"] = envelope.get("settings", legacy_settings)
    return ProviderCapabilityView.model_validate(probe)


def _stored_queue(raw_models: Any) -> ProviderQueueSettings:
    return ProviderQueueSettings.model_validate(
        _json_object(raw_models).get("queue", {})
    )


def _stored_decision(raw_models: Any) -> DecisionProviderOptions | None:
    raw = _json_object(raw_models).get("decision")
    if raw is None:
        return None
    return DecisionProviderOptions.model_validate(raw)


def _unpack_capability_models(raw: Any) -> dict[ProviderCapability, str]:
    parsed = json.loads(raw) if isinstance(raw, str) else (raw or {})
    inner = parsed.get("models") if isinstance(parsed, dict) else {}
    if not isinstance(inner, dict):
        return {}
    result: dict[ProviderCapability, str] = {}
    for cap in ALL_PROVIDER_CAPABILITIES:
        val = inner.get(cap)
        if isinstance(val, str) and val.strip():
            result[cap] = val.strip()
    return result


@dataclass
class _StoredSecret:
    id: UUID
    logical_ref: str
    cipher: bytes
    key_version: int
    rotated_at: datetime


@dataclass
class _StoredProvider:
    view: ProviderView
    key_scope_hash: str | None
    secret: _StoredSecret | None


class InMemoryProviderStore:
    """In-memory AI provider source store with real AEAD secret encryption."""

    def __init__(self, cipher: ChatCipher) -> None:
        self._cipher = cipher
        self._providers: dict[UUID, dict[UUID, _StoredProvider]] = {}
        self._usage: dict[UUID, list[UsageLedgerEntry]] = {}
        self._audit: dict[UUID, list[ProviderAuditEvent]] = {}

    def _bucket(self, owner_id: UUID) -> dict[UUID, _StoredProvider]:
        return self._providers.setdefault(owner_id, {})

    async def list_providers(self, owner_id: UUID) -> list[ProviderView]:
        items = [item.view for item in self._bucket(owner_id).values()]
        items.sort(
            key=lambda item: (
                not item.is_default,
                item.fallback_order,
                item.provider_key,
            )
        )
        return items

    async def get_provider(self, owner_id: UUID, provider_id: UUID) -> ProviderView:
        stored = self._bucket(owner_id).get(provider_id)
        if stored is None:
            raise ProviderNotFound("Provider not found")
        return stored.view

    async def create_provider(
        self, owner_id: UUID, record: ProviderCreateRecord
    ) -> ProviderView:
        caps = normalize_capabilities(record.capabilities)
        cap_models = normalize_capability_models(record.capability_models, caps)
        has_llm = "llm" in caps

        bucket = self._bucket(owner_id)
        for existing in bucket.values():
            if existing.view.provider_key == record.provider_key:
                raise ProviderConflict(
                    "duplicate_provider_key", "Provider key already exists"
                )
            if (
                has_llm
                and "llm" in existing.view.capabilities
                and record.key_scope_hash is not None
                and existing.key_scope_hash == record.key_scope_hash
            ):
                raise ProviderConflict(
                    "duplicate_key_scope",
                    "Duplicate LLM key scope is blocked to enforce single-request concurrency",
                )

        now = datetime.now(UTC)
        if record.is_default and has_llm:
            for existing in bucket.values():
                if "llm" in existing.view.capabilities and existing.view.is_default:
                    existing.view = existing.view.model_copy(
                        update={"is_default": False, "updated_at": now}
                    )

        provider_id = uuid4()
        stored_secret: _StoredSecret | None = None
        if record.api_key is not None and record.api_key.strip():
            logical_ref = f"secret://provider/{record.provider_key}"
            cipher_bytes, key_version = self._cipher.encrypt(
                record.api_key.strip(), _secret_binding(owner_id, logical_ref)
            )
            stored_secret = _StoredSecret(
                id=uuid4(),
                logical_ref=logical_ref,
                cipher=cipher_bytes,
                key_version=key_version,
                rotated_at=now,
            )

        view = ProviderView(
            id=provider_id,
            provider_key=record.provider_key,
            adapter_type=record.adapter_type,
            endpoint=record.endpoint,
            capabilities=caps,
            capability_models=cap_models,
            secret_ref=stored_secret.logical_ref if stored_secret else None,
            has_secret=stored_secret is not None,
            secret_rotated_at=stored_secret.rotated_at if stored_secret else None,
            max_concurrent_requests=1,
            timeout_seconds=record.timeout_seconds,
            is_default=record.is_default,
            enabled=record.enabled,
            allow_fallback=record.allow_fallback,
            fallback_order=record.fallback_order,
            capability=ProviderCapabilityView(),
            speech_options=record.speech_options,
            queue=record.queue,
            decision_options=record.decision_options,
            usage_policy=record.usage_policy,
            policy_version=1,
            created_at=now,
            updated_at=now,
        )
        bucket[provider_id] = _StoredProvider(
            view=view,
            key_scope_hash=record.key_scope_hash,
            secret=stored_secret,
        )
        return view

    async def update_provider(
        self, owner_id: UUID, provider_id: UUID, record: ProviderUpdateRecord
    ) -> ProviderView:
        bucket = self._bucket(owner_id)
        stored = bucket.get(provider_id)
        if stored is None:
            raise ProviderNotFound("Provider not found")

        new_caps = (
            normalize_capabilities(record.capabilities)
            if record.capabilities is not None
            else stored.view.capabilities
        )
        has_llm = "llm" in new_caps
        new_scope = (
            record.key_scope_hash
            if record.update_key_scope_hash
            else stored.key_scope_hash
        )
        if has_llm and new_scope is not None:
            for other_id, other in bucket.items():
                if (
                    other_id != provider_id
                    and "llm" in other.view.capabilities
                    and other.key_scope_hash == new_scope
                ):
                    raise ProviderConflict(
                        "duplicate_key_scope",
                        "Duplicate LLM key scope is blocked to enforce single-request concurrency",
                    )

        now = datetime.now(UTC)
        new_default = (
            record.is_default
            if record.is_default is not None
            else stored.view.is_default
        )
        if new_default and has_llm:
            for other_id, other in bucket.items():
                if (
                    other_id != provider_id
                    and "llm" in other.view.capabilities
                    and other.view.is_default
                ):
                    other.view = other.view.model_copy(
                        update={"is_default": False, "updated_at": now}
                    )

        secret = stored.secret
        if record.clear_secret:
            secret = None
        elif record.api_key is not None and record.api_key.strip():
            logical_ref = (
                secret.logical_ref
                if secret is not None
                else f"secret://provider/{stored.view.provider_key}"
            )
            cipher_bytes, key_version = self._cipher.encrypt(
                record.api_key.strip(), _secret_binding(owner_id, logical_ref)
            )
            secret = _StoredSecret(
                id=secret.id if secret is not None else uuid4(),
                logical_ref=logical_ref,
                cipher=cipher_bytes,
                key_version=key_version,
                rotated_at=now,
            )

        merged_models = (
            record.capability_models
            if record.capability_models is not None
            else stored.view.capability_models
        )
        new_models = normalize_capability_models(merged_models, new_caps)

        updated_view = stored.view.model_copy(
            update={
                "endpoint": (
                    record.endpoint
                    if record.endpoint is not None
                    else stored.view.endpoint
                ),
                "capabilities": new_caps,
                "capability": stored.view.capability.model_copy(
                    update={
                        "settings": stored.view.capability.settings.patched(
                            record.capability_settings
                        )
                    }
                )
                if record.capability_settings is not None
                else stored.view.capability,
                "capability_models": new_models,
                "secret_ref": secret.logical_ref if secret is not None else None,
                "has_secret": secret is not None,
                "secret_rotated_at": secret.rotated_at if secret is not None else None,
                "timeout_seconds": (
                    record.timeout_seconds
                    if record.timeout_seconds is not None
                    else stored.view.timeout_seconds
                ),
                "is_default": new_default,
                "enabled": (
                    record.enabled
                    if record.enabled is not None
                    else stored.view.enabled
                ),
                "allow_fallback": (
                    record.allow_fallback
                    if record.allow_fallback is not None
                    else stored.view.allow_fallback
                ),
                "fallback_order": (
                    record.fallback_order
                    if record.fallback_order is not None
                    else stored.view.fallback_order
                ),
                "speech_options": record.speech_options
                if record.speech_options is not None
                else stored.view.speech_options,
                "queue": stored.view.queue.patched(record.queue)
                if record.queue is not None
                else stored.view.queue,
                "decision_options": record.decision_options
                if record.decision_options is not None
                else stored.view.decision_options,
                "usage_policy": (
                    record.usage_policy
                    if record.usage_policy is not None
                    else stored.view.usage_policy
                ),
                "policy_version": stored.view.policy_version + 1,
                "updated_at": now,
            }
        )
        stored.view = updated_view
        stored.secret = secret
        stored.key_scope_hash = new_scope
        return updated_view

    async def delete_provider(self, owner_id: UUID, provider_id: UUID) -> None:
        bucket = self._bucket(owner_id)
        if provider_id not in bucket:
            raise ProviderNotFound("Provider not found")
        del bucket[provider_id]

    async def update_capability(
        self, owner_id: UUID, provider_id: UUID, capability: ProviderCapabilityView
    ) -> ProviderView:
        stored = self._bucket(owner_id).get(provider_id)
        if stored is None:
            raise ProviderNotFound("Provider not found")
        stored.view = stored.view.model_copy(
            update={
                "capability": capability.model_copy(
                    update={"settings": stored.view.capability.settings}
                ),
                "updated_at": datetime.now(UTC),
            }
        )
        return stored.view

    async def read_secret(self, owner_id: UUID, provider_id: UUID) -> str | None:
        stored = self._bucket(owner_id).get(provider_id)
        if stored is None:
            raise ProviderNotFound("Provider not found")
        if stored.secret is None:
            return None
        return self._cipher.decrypt(
            stored.secret.cipher,
            stored.secret.key_version,
            _secret_binding(owner_id, stored.secret.logical_ref),
        )

    async def record_usage(
        self, owner_id: UUID, record: UsageRecordLike
    ) -> UsageLedgerEntry:
        entry = UsageLedgerEntry(
            id=uuid4(),
            provider_id=record.provider_id,
            provider_key=record.provider_key,
            request_id=record.request_id,
            model=record.model,
            outcome=record.outcome,
            error_code=record.error_code,
            prompt_tokens=record.prompt_tokens,
            completion_tokens=record.completion_tokens,
            total_tokens=record.total_tokens,
            measured=record.measured,
            latency_ms=record.latency_ms,
            ttft_ms=record.ttft_ms,
            estimated_cost=record.estimated_cost,
            currency=record.currency,
            soft_limit_warning=record.soft_limit_warning,
            occurred_at=record.occurred_at,
            pricing_version=record.pricing_version,
            unit=record.unit,
            audio_seconds=record.audio_seconds,
            period_utc=_period_utc(record.occurred_at),
        )
        self._usage.setdefault(owner_id, []).insert(0, entry)
        return entry

    async def windowed_usage(
        self,
        owner_id: UUID,
        provider_id: UUID,
        *,
        metric: UsageMetric,
        window: UsageWindow,
    ) -> float:
        since = _window_start_utc(window)
        entries = [
            e
            for e in self._usage.get(owner_id, [])
            if e.provider_id == provider_id
            and e.occurred_at >= since
            and e.outcome != "quota_blocked"
        ]
        if metric == "requests":
            return float(len(entries))
        if metric == "tokens":
            return float(sum(e.total_tokens for e in entries))
        if metric == "audio_seconds":
            return float(sum(e.audio_seconds or 0.0 for e in entries))
        return float(sum(e.estimated_cost or 0.0 for e in entries))

    async def usage_summary(
        self,
        owner_id: UUID,
        *,
        provider_id: UUID | None = None,
        before: datetime | None = None,
        limit: int = 50,
    ) -> UsageSummary:
        entries = self._usage.get(owner_id, [])
        if provider_id is not None:
            entries = [e for e in entries if e.provider_id == provider_id]
        return _summarize_usage(entries, before=before, limit=limit)

    async def append_audit(self, owner_id: UUID, event: ProviderAuditEvent) -> None:
        self._audit.setdefault(owner_id, []).insert(0, event)

    async def list_audit(
        self, owner_id: UUID, *, limit: int = 50
    ) -> list[ProviderAuditEvent]:
        return self._audit.get(owner_id, [])[:limit]


class PostgresProviderStore:
    """PostgreSQL implementation for unified AI provider sources, secrets, audit, and usage."""

    def __init__(self, session_factory, cipher: ChatCipher) -> None:
        self._sessions = session_factory
        self._cipher = cipher

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        async with session_scope(self._sessions) as session:
            yield session

    @staticmethod
    def _row_to_view(row: Any) -> ProviderView:
        capability = _stored_capability(row["capability"], row["capability_models"])
        usage_policy = UsagePolicyConfig(
            mode=row["up_mode"],
            metric=row["up_metric"],
            window=row["up_window_unit"],
            threshold=row["up_threshold"],
            cost_per_1k_input_tokens=row["up_cost_in"],
            cost_per_1k_output_tokens=row["up_cost_out"],
            currency=row["up_currency"],
            version=row["up_version"],
        )
        caps = normalize_capabilities(list(row["capabilities"]))
        cap_models = normalize_capability_models(
            _unpack_capability_models(row["capability_models"]), caps
        )
        return ProviderView(
            id=row["id"],
            provider_key=row["provider_key"],
            adapter_type=row["adapter_type"],
            endpoint=row["endpoint"],
            capabilities=caps,
            capability_models=cap_models,
            secret_ref=row["logical_ref"],
            has_secret=row["secret_ref_id"] is not None,
            secret_rotated_at=row["rotated_at"],
            max_concurrent_requests=1,
            timeout_seconds=row["timeout_seconds"],
            is_default=row["is_default"],
            enabled=row["enabled"],
            allow_fallback=row["allow_fallback"],
            fallback_order=row["fallback_order"],
            capability=capability,
            speech_options=ProviderSpeechOptions.model_validate(
                json.loads(row["capability_speech_options"])
                if isinstance(row["capability_speech_options"], str)
                else row["capability_speech_options"]
            ),
            usage_policy=usage_policy,
            queue=_stored_queue(row["capability_models"]),
            decision_options=_stored_decision(row["capability_models"]),
            policy_version=row["policy_version"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _select_base(self):
        return (
            select(
                provider.c.id,
                provider.c.provider_key,
                provider.c.adapter_type,
                provider.c.endpoint,
                provider.c.capabilities,
                provider.c.capability_models,
                provider.c.capability_speech_options,
                provider.c.secret_ref_id,
                provider.c.timeout_seconds,
                provider.c.is_default,
                provider.c.enabled,
                provider.c.allow_fallback,
                provider.c.fallback_order,
                provider.c.capability,
                provider.c.policy_version,
                provider.c.created_at,
                provider.c.updated_at,
                secret_ref.c.logical_ref,
                secret_ref.c.rotated_at,
                usage_policy.c.mode.label("up_mode"),
                usage_policy.c.metric.label("up_metric"),
                usage_policy.c.window_unit.label("up_window_unit"),
                usage_policy.c.threshold.label("up_threshold"),
                usage_policy.c.cost_per_1k_input_tokens.label("up_cost_in"),
                usage_policy.c.cost_per_1k_output_tokens.label("up_cost_out"),
                usage_policy.c.currency.label("up_currency"),
                usage_policy.c.version.label("up_version"),
            )
            .select_from(provider)
            .outerjoin(secret_ref, secret_ref.c.id == provider.c.secret_ref_id)
            .join(usage_policy, usage_policy.c.provider_id == provider.c.id)
        )

    async def list_providers(self, owner_id: UUID) -> list[ProviderView]:
        try:
            async with self._connection() as session:
                rows = (
                    (
                        await session.execute(
                            self._select_base()
                            .where(provider.c.owner_id == owner_id)
                            .order_by(
                                provider.c.is_default.desc(),
                                provider.c.fallback_order,
                                provider.c.provider_key,
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc
        return [self._row_to_view(row) for row in rows]

    async def get_provider(self, owner_id: UUID, provider_id: UUID) -> ProviderView:
        try:
            async with self._connection() as session:
                row = (
                    (
                        await session.execute(
                            self._select_base().where(
                                provider.c.owner_id == owner_id,
                                provider.c.id == provider_id,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc
        if row is None:
            raise ProviderNotFound("Provider not found")
        return self._row_to_view(row)

    async def create_provider(
        self, owner_id: UUID, record: ProviderCreateRecord
    ) -> ProviderView:
        caps = normalize_capabilities(record.capabilities)
        cap_models = normalize_capability_models(record.capability_models, caps)
        kind = primary_capability(caps)
        provider_id = uuid4()
        secret_id: UUID | None = None
        now = datetime.now(UTC)
        try:
            async with self._connection() as session, session.begin():
                if record.is_default and "llm" in caps:
                    await session.execute(
                        update(provider)
                        .where(
                            provider.c.owner_id == owner_id,
                            literal("llm") == any_(provider.c.capabilities),
                            provider.c.is_default.is_(True),
                        )
                        .values(is_default=False, updated_at=now)
                    )
                if record.api_key is not None and record.api_key.strip():
                    logical_ref = f"secret://provider/{record.provider_key}"
                    cipher_bytes, key_version = self._cipher.encrypt(
                        record.api_key.strip(), _secret_binding(owner_id, logical_ref)
                    )
                    secret_id = uuid4()
                    await session.execute(
                        secret_ref.insert().values(
                            id=secret_id,
                            owner_id=owner_id,
                            logical_ref=logical_ref,
                            key_version=key_version,
                            secret_cipher=cipher_bytes,
                            rotated_at=now,
                        )
                    )
                await session.execute(
                    provider.insert().values(
                        id=provider_id,
                        owner_id=owner_id,
                        kind=kind,
                        provider_key=record.provider_key,
                        adapter_type=record.adapter_type,
                        endpoint=record.endpoint,
                        model_or_voice=cap_models.get("llm"),
                        capabilities=caps,
                        capability_models=_pack_capability_models(
                            cap_models,
                            queue=record.queue,
                            decision=record.decision_options,
                        ),
                        capability_speech_options=record.speech_options.model_dump(
                            mode="json"
                        ),
                        secret_ref_id=secret_id,
                        key_scope_hash=record.key_scope_hash,
                        max_concurrent_requests=1,
                        capability=ProviderCapabilityView().model_dump(
                            mode="json", exclude={"settings"}
                        ),
                        timeout_seconds=record.timeout_seconds,
                        is_default=record.is_default,
                        enabled=record.enabled,
                        allow_fallback=record.allow_fallback,
                        fallback_order=record.fallback_order,
                        policy_version=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
                up = record.usage_policy
                await session.execute(
                    usage_policy.insert().values(
                        provider_id=provider_id,
                        metric=up.metric,
                        window_unit=up.window,
                        mode=up.mode,
                        threshold=up.threshold,
                        cost_per_1k_input_tokens=up.cost_per_1k_input_tokens,
                        cost_per_1k_output_tokens=up.cost_per_1k_output_tokens,
                        currency=up.currency,
                        version=1,
                    )
                )
        except SQLAlchemyError as exc:
            if is_unique_violation(exc):
                if "key_scope" in constraint_name(exc):
                    raise ProviderConflict(
                        "duplicate_key_scope",
                        "Duplicate LLM key scope is blocked to enforce single-request concurrency",
                    ) from exc
                raise ProviderConflict(
                    "duplicate_provider_key", "Provider key already exists"
                ) from exc
            raise ProviderUnavailable from exc
        except OSError as exc:
            raise ProviderUnavailable from exc
        return await self.get_provider(owner_id, provider_id)

    async def update_provider(
        self, owner_id: UUID, provider_id: UUID, record: ProviderUpdateRecord
    ) -> ProviderView:
        now = datetime.now(UTC)
        try:
            async with self._connection() as session, session.begin():
                current = (
                    (
                        await session.execute(
                            select(
                                provider.c.id,
                                provider.c.provider_key,
                                provider.c.endpoint,
                                provider.c.capabilities,
                                provider.c.capability_models,
                                provider.c.capability,
                                provider.c.secret_ref_id,
                                provider.c.key_scope_hash,
                                provider.c.timeout_seconds,
                                provider.c.is_default,
                                provider.c.enabled,
                                provider.c.allow_fallback,
                                provider.c.fallback_order,
                                provider.c.policy_version,
                            )
                            .where(
                                provider.c.owner_id == owner_id,
                                provider.c.id == provider_id,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .first()
                )
                if current is None:
                    raise ProviderNotFound("Provider not found")

                new_caps = (
                    normalize_capabilities(record.capabilities)
                    if record.capabilities is not None
                    else normalize_capabilities(list(current["capabilities"]))
                )
                kind = primary_capability(new_caps)
                new_default = (
                    record.is_default
                    if record.is_default is not None
                    else bool(current["is_default"])
                )
                if new_default and "llm" in new_caps:
                    await session.execute(
                        update(provider)
                        .where(
                            provider.c.owner_id == owner_id,
                            literal("llm") == any_(provider.c.capabilities),
                            provider.c.id != provider_id,
                            provider.c.is_default.is_(True),
                        )
                        .values(is_default=False, updated_at=now)
                    )

                secret_ref_id = current["secret_ref_id"]
                if record.clear_secret and secret_ref_id is not None:
                    await session.execute(
                        update(provider)
                        .where(provider.c.id == provider_id)
                        .values(secret_ref_id=None)
                    )
                    await session.execute(
                        delete(secret_ref).where(secret_ref.c.id == secret_ref_id)
                    )
                    secret_ref_id = None
                elif record.api_key is not None and record.api_key.strip():
                    logical_ref = f"secret://provider/{current['provider_key']}"
                    cipher_bytes, key_version = self._cipher.encrypt(
                        record.api_key.strip(), _secret_binding(owner_id, logical_ref)
                    )
                    if secret_ref_id is not None:
                        await session.execute(
                            update(secret_ref)
                            .where(secret_ref.c.id == secret_ref_id)
                            .values(
                                key_version=key_version,
                                secret_cipher=cipher_bytes,
                                rotated_at=now,
                            )
                        )
                    else:
                        secret_ref_id = uuid4()
                        await session.execute(
                            secret_ref.insert().values(
                                id=secret_ref_id,
                                owner_id=owner_id,
                                logical_ref=logical_ref,
                                key_version=key_version,
                                secret_cipher=cipher_bytes,
                                rotated_at=now,
                            )
                        )

                existing_models = _unpack_capability_models(
                    current["capability_models"]
                )
                merged_models = (
                    record.capability_models
                    if record.capability_models is not None
                    else existing_models
                )
                new_models = normalize_capability_models(merged_models, new_caps)
                settings = _stored_capability(
                    current["capability"], current["capability_models"]
                ).settings
                if record.capability_settings is not None:
                    settings = settings.patched(record.capability_settings)
                queue = (
                    _stored_queue(current["capability_models"]).patched(record.queue)
                    if record.queue is not None
                    else None
                )

                new_scope = (
                    record.key_scope_hash
                    if record.update_key_scope_hash
                    else current["key_scope_hash"]
                )
                new_capability = dict(current["capability"])
                new_capability.pop("settings", None)
                await session.execute(
                    update(provider)
                    .where(
                        provider.c.owner_id == owner_id,
                        provider.c.id == provider_id,
                    )
                    .values(
                        kind=kind,
                        endpoint=(
                            record.endpoint
                            if record.endpoint is not None
                            else current["endpoint"]
                        ),
                        model_or_voice=new_models.get("llm"),
                        capabilities=new_caps,
                        capability_models=_pack_capability_models(
                            new_models,
                            settings=settings,
                            queue=queue,
                            decision=record.decision_options,
                            existing=current["capability_models"],
                        ),
                        capability=new_capability,
                        secret_ref_id=secret_ref_id,
                        key_scope_hash=new_scope,
                        timeout_seconds=(
                            record.timeout_seconds
                            if record.timeout_seconds is not None
                            else current["timeout_seconds"]
                        ),
                        is_default=new_default,
                        enabled=(
                            record.enabled
                            if record.enabled is not None
                            else current["enabled"]
                        ),
                        allow_fallback=(
                            record.allow_fallback
                            if record.allow_fallback is not None
                            else current["allow_fallback"]
                        ),
                        fallback_order=(
                            record.fallback_order
                            if record.fallback_order is not None
                            else current["fallback_order"]
                        ),
                        policy_version=provider.c.policy_version + 1,
                        updated_at=now,
                    )
                )
                if record.speech_options is not None:
                    await session.execute(
                        update(provider)
                        .where(
                            provider.c.id == provider_id,
                            provider.c.owner_id == owner_id,
                        )
                        .values(
                            capability_speech_options=record.speech_options.model_dump(
                                mode="json"
                            )
                        )
                    )
                if record.usage_policy is not None:
                    up = record.usage_policy
                    await session.execute(
                        update(usage_policy)
                        .where(usage_policy.c.provider_id == provider_id)
                        .values(
                            metric=up.metric,
                            window_unit=up.window,
                            mode=up.mode,
                            threshold=up.threshold,
                            cost_per_1k_input_tokens=up.cost_per_1k_input_tokens,
                            cost_per_1k_output_tokens=up.cost_per_1k_output_tokens,
                            currency=up.currency,
                            version=usage_policy.c.version + 1,
                        )
                    )
        except ProviderNotFound:
            raise
        except SQLAlchemyError as exc:
            if is_unique_violation(exc):
                if "key_scope" in constraint_name(exc):
                    raise ProviderConflict(
                        "duplicate_key_scope",
                        "Duplicate LLM key scope is blocked to enforce single-request concurrency",
                    ) from exc
                raise ProviderConflict(
                    "duplicate_provider_key", "Provider key already exists"
                ) from exc
            raise ProviderUnavailable from exc
        except OSError as exc:
            raise ProviderUnavailable from exc
        return await self.get_provider(owner_id, provider_id)

    async def delete_provider(self, owner_id: UUID, provider_id: UUID) -> None:
        try:
            async with self._connection() as session, session.begin():
                row = (
                    await session.execute(
                        delete(provider)
                        .where(
                            provider.c.owner_id == owner_id,
                            provider.c.id == provider_id,
                        )
                        .returning(provider.c.secret_ref_id)
                    )
                ).first()
                if row is None:
                    raise ProviderNotFound("Provider not found")
                if row[0] is not None:
                    await session.execute(
                        delete(secret_ref).where(secret_ref.c.id == row[0])
                    )
        except ProviderNotFound:
            raise
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc

    async def migrate_capability_settings(self) -> int:
        """Idempotent config repair: preserve manual settings outside strict probe v1.

        The model envelope remains readable by legacy code. No schema change or
        down migration is needed; old builds do not implement manual overrides.
        """
        try:
            async with self._connection() as session, session.begin():
                rows = (
                    (
                        await session.execute(
                            select(
                                provider.c.id,
                                provider.c.capability,
                                provider.c.capability_models,
                            )
                            .where(provider.c.capability.has_key("settings"))
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    capability = _stored_capability(
                        row["capability"], row["capability_models"]
                    )
                    envelope = _pack_capability_settings(
                        row["capability_models"], capability.settings
                    )
                    new_capability = dict(row["capability"])
                    new_capability.pop("settings", None)
                    await session.execute(
                        update(provider)
                        .where(provider.c.id == row["id"])
                        .values(
                            capability=new_capability,
                            capability_models=envelope,
                        )
                    )
                return len(rows)
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc

    async def update_capability(
        self, owner_id: UUID, provider_id: UUID, capability: ProviderCapabilityView
    ) -> ProviderView:
        try:
            async with self._connection() as session, session.begin():
                current = (
                    (
                        await session.execute(
                            select(provider.c.capability, provider.c.capability_models)
                            .where(
                                provider.c.owner_id == owner_id,
                                provider.c.id == provider_id,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .first()
                )
                if current is None:
                    raise ProviderNotFound("Provider not found")
                settings = _stored_capability(
                    current["capability"], current["capability_models"]
                ).settings
                envelope = _pack_capability_settings(
                    current["capability_models"], settings
                )
                await session.execute(
                    update(provider)
                    .where(
                        provider.c.owner_id == owner_id,
                        provider.c.id == provider_id,
                    )
                    .values(
                        capability=capability.model_dump(
                            mode="json", exclude={"settings"}
                        ),
                        updated_at=datetime.now(UTC),
                        capability_models=envelope,
                    )
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc
        return await self.get_provider(owner_id, provider_id)

    async def read_secret(self, owner_id: UUID, provider_id: UUID) -> str | None:
        try:
            async with self._connection() as session:
                row = (
                    (
                        await session.execute(
                            select(
                                provider.c.id,
                                secret_ref.c.logical_ref,
                                secret_ref.c.key_version,
                                secret_ref.c.secret_cipher,
                            )
                            .select_from(provider)
                            .outerjoin(
                                secret_ref, secret_ref.c.id == provider.c.secret_ref_id
                            )
                            .where(
                                provider.c.owner_id == owner_id,
                                provider.c.id == provider_id,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc
        if row is None:
            raise ProviderNotFound("Provider not found")
        if row["secret_cipher"] is None:
            return None
        return self._cipher.decrypt(
            bytes(row["secret_cipher"]),
            int(row["key_version"]),
            _secret_binding(owner_id, str(row["logical_ref"])),
        )

    async def record_usage(
        self, owner_id: UUID, record: UsageRecordLike
    ) -> UsageLedgerEntry:
        entry_id = uuid4()
        try:
            async with self._connection() as session, session.begin():
                await session.execute(
                    usage_ledger.insert().values(
                        id=entry_id,
                        owner_id=owner_id,
                        provider_id=record.provider_id,
                        provider_key=record.provider_key,
                        request_id=record.request_id,
                        model=record.model,
                        outcome=record.outcome,
                        error_code=record.error_code,
                        prompt_tokens=record.prompt_tokens,
                        completion_tokens=record.completion_tokens,
                        total_tokens=record.total_tokens,
                        measured=record.measured,
                        latency_ms=record.latency_ms,
                        ttft_ms=record.ttft_ms,
                        estimated_cost=record.estimated_cost,
                        currency=record.currency,
                        soft_limit_warning=record.soft_limit_warning,
                        pricing_version=record.pricing_version,
                        unit=record.unit,
                        audio_seconds=record.audio_seconds,
                        period_utc=_period_utc(record.occurred_at),
                        occurred_at=record.occurred_at,
                    )
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc
        return UsageLedgerEntry(
            id=entry_id,
            provider_id=record.provider_id,
            provider_key=record.provider_key,
            request_id=record.request_id,
            model=record.model,
            outcome=record.outcome,
            error_code=record.error_code,
            prompt_tokens=record.prompt_tokens,
            completion_tokens=record.completion_tokens,
            total_tokens=record.total_tokens,
            measured=record.measured,
            latency_ms=record.latency_ms,
            ttft_ms=record.ttft_ms,
            estimated_cost=record.estimated_cost,
            currency=record.currency,
            soft_limit_warning=record.soft_limit_warning,
            occurred_at=record.occurred_at,
            pricing_version=record.pricing_version,
            unit=record.unit,
            audio_seconds=record.audio_seconds,
            period_utc=_period_utc(record.occurred_at),
        )

    async def windowed_usage(
        self,
        owner_id: UUID,
        provider_id: UUID,
        *,
        metric: UsageMetric,
        window: UsageWindow,
    ) -> float:
        since = _window_start_utc(window)
        expr = {
            "requests": func.count().cast(Float),
            "tokens": func.coalesce(func.sum(usage_ledger.c.total_tokens), 0).cast(
                Float
            ),
            "audio_seconds": func.coalesce(
                func.sum(func.coalesce(usage_ledger.c.audio_seconds, 0)), 0
            ).cast(Float),
            "cost": func.coalesce(
                func.sum(func.coalesce(usage_ledger.c.estimated_cost, 0)), 0
            ).cast(Float),
        }[metric]
        try:
            async with self._connection() as session:
                val: Any = await session.scalar(
                    select(expr).where(
                        usage_ledger.c.owner_id == owner_id,
                        usage_ledger.c.provider_id == provider_id,
                        usage_ledger.c.occurred_at >= since,
                        usage_ledger.c.outcome != "quota_blocked",
                    )
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc
        return float(val or 0.0)

    async def usage_summary(
        self,
        owner_id: UUID,
        *,
        provider_id: UUID | None = None,
        before: datetime | None = None,
        limit: int = 50,
    ) -> UsageSummary:
        provider_filter = (
            usage_ledger.c.provider_id == provider_id
            if provider_id is not None
            else usage_ledger.c.provider_id.is_not(None)
        )
        try:
            async with self._connection() as session:
                agg = (
                    (
                        await session.execute(
                            select(
                                func.count().label("total_requests"),
                                func.count()
                                .filter(usage_ledger.c.outcome == "succeeded")
                                .label("succeeded_count"),
                                func.count()
                                .filter(usage_ledger.c.outcome == "rate_limited")
                                .label("rate_limited_count"),
                                func.count()
                                .filter(usage_ledger.c.outcome == "timeout")
                                .label("timeout_count"),
                                func.count()
                                .filter(usage_ledger.c.outcome == "quota_blocked")
                                .label("quota_blocked_count"),
                                func.count()
                                .filter(
                                    usage_ledger.c.outcome.not_in(
                                        (
                                            "succeeded",
                                            "cancelled",
                                            "rate_limited",
                                            "timeout",
                                            "quota_blocked",
                                        )
                                    )
                                )
                                .label("failed_count"),
                                func.coalesce(
                                    func.sum(usage_ledger.c.total_tokens).filter(
                                        usage_ledger.c.measured
                                    ),
                                    0,
                                ).label("measured_tokens"),
                                func.coalesce(
                                    func.sum(usage_ledger.c.total_tokens).filter(
                                        ~usage_ledger.c.measured
                                    ),
                                    0,
                                ).label("estimated_tokens"),
                                func.coalesce(
                                    func.sum(
                                        func.coalesce(usage_ledger.c.audio_seconds, 0)
                                    ).filter(usage_ledger.c.measured),
                                    0,
                                )
                                .cast(Float)
                                .label("measured_audio_seconds"),
                                func.coalesce(
                                    func.sum(
                                        func.coalesce(usage_ledger.c.audio_seconds, 0)
                                    ).filter(~usage_ledger.c.measured),
                                    0,
                                )
                                .cast(Float)
                                .label("estimated_audio_seconds"),
                                func.coalesce(
                                    func.sum(
                                        func.coalesce(usage_ledger.c.estimated_cost, 0)
                                    ),
                                    0,
                                )
                                .cast(Float)
                                .label("estimated_cost"),
                                func.coalesce(
                                    func.max(usage_ledger.c.currency), "USD"
                                ).label("currency"),
                                func.array_agg(
                                    func.distinct(usage_ledger.c.pricing_version)
                                ).label("pricing_versions"),
                            ).where(
                                usage_ledger.c.owner_id == owner_id,
                                provider_filter,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                rows = (
                    (
                        await session.execute(
                            select(usage_ledger)
                            .where(
                                usage_ledger.c.owner_id == owner_id,
                                provider_filter,
                                *(
                                    (usage_ledger.c.occurred_at < before,)
                                    if before is not None
                                    else ()
                                ),
                            )
                            .order_by(usage_ledger.c.occurred_at.desc())
                            .limit(limit + 1)
                        )
                    )
                    .mappings()
                    .all()
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc
        entries = [
            UsageLedgerEntry(
                id=row["id"],
                provider_id=row["provider_id"],
                provider_key=row["provider_key"],
                request_id=row["request_id"],
                model=row["model"],
                outcome=row["outcome"],
                error_code=row["error_code"],
                prompt_tokens=row["prompt_tokens"],
                completion_tokens=row["completion_tokens"],
                total_tokens=row["total_tokens"],
                measured=row["measured"],
                latency_ms=row["latency_ms"],
                ttft_ms=row["ttft_ms"],
                estimated_cost=row["estimated_cost"],
                currency=row["currency"],
                soft_limit_warning=row["soft_limit_warning"],
                occurred_at=row["occurred_at"],
                pricing_version=row["pricing_version"],
                unit=row["unit"],
                audio_seconds=row["audio_seconds"],
                period_utc=row["period_utc"],
            )
            for row in rows[:limit]
        ]
        next_cursor = entries[-1].occurred_at if len(rows) > limit and entries else None
        pricing_versions = sorted(
            {
                int(version)
                for version in (
                    (agg["pricing_versions"] or []) if agg else []
                )
                if version is not None
            }
        )
        return UsageSummary(
            total_requests=int(agg["total_requests"]) if agg else 0,
            succeeded_count=int(agg["succeeded_count"]) if agg else 0,
            failed_count=int(agg["failed_count"]) if agg else 0,
            rate_limited_count=int(agg["rate_limited_count"]) if agg else 0,
            timeout_count=int(agg["timeout_count"]) if agg else 0,
            quota_blocked_count=int(agg["quota_blocked_count"]) if agg else 0,
            measured_tokens=int(agg["measured_tokens"]) if agg else 0,
            estimated_tokens=int(agg["estimated_tokens"]) if agg else 0,
            measured_audio_seconds=(
                round(float(agg["measured_audio_seconds"]), 6) if agg else 0.0
            ),
            estimated_audio_seconds=(
                round(float(agg["estimated_audio_seconds"]), 6) if agg else 0.0
            ),
            estimated_cost=round(float(agg["estimated_cost"]), 6) if agg else 0.0,
            currency=str(agg["currency"]) if agg else "USD",
            pricing_versions=pricing_versions,
            recent=entries,
            next_cursor=next_cursor,
        )

    async def append_audit(self, owner_id: UUID, event: ProviderAuditEvent) -> None:
        try:
            async with self._connection() as session, session.begin():
                await session.execute(
                    provider_audit.insert().values(
                        event_id=event.event_id,
                        owner_id=owner_id,
                        provider_id=event.provider_id,
                        action=event.action,
                        occurred_at=event.occurred_at,
                        record=event.model_dump(mode="json"),
                    )
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc

    async def list_audit(
        self, owner_id: UUID, *, limit: int = 50
    ) -> list[ProviderAuditEvent]:
        try:
            async with self._connection() as session:
                rows = (
                    (
                        await session.execute(
                            select(provider_audit.c.record)
                            .where(provider_audit.c.owner_id == owner_id)
                            .order_by(provider_audit.c.occurred_at.desc())
                            .limit(limit)
                        )
                    )
                    .scalars()
                    .all()
                )
        except (SQLAlchemyError, OSError) as exc:
            raise ProviderUnavailable from exc
        return [
            ProviderAuditEvent.model_validate(
                json.loads(record) if isinstance(record, str) else record
            )
            for record in rows
        ]
