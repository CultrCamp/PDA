"""Unified AI Provider source registry, multi-capability bindings, write-only secrets, audit, and usage ledger."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

import asyncpg
from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, model_validator

from pda_persistence.settings import ChatCipher
from pda_request_queue import QueueConfig

type AICapability = Literal["llm", "stt", "tts", "embedding", "vision"]
type ProviderAdapterType = Literal["openai_compatible", "typecast"]
type LimitMode = Literal["unlimited", "soft", "hard"]
type UsageMetric = Literal["requests", "tokens", "cost"]
type UsageWindow = Literal["day", "month"]
type TestStatus = Literal["untested", "ok", "error", "unsupported"]

ALL_AI_CAPABILITIES: tuple[AICapability, ...] = (
    "llm",
    "stt",
    "tts",
    "embedding",
    "vision",
)
IMPLEMENTED_CAPABILITIES: tuple[AICapability, ...] = ("llm", "stt", "tts", "embedding")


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
    capabilities: list[AICapability] | tuple[AICapability, ...],
) -> list[AICapability]:
    ordered: list[AICapability] = []
    for cap in ALL_AI_CAPABILITIES:
        if cap in capabilities:
            ordered.append(cap)
    if not ordered:
        raise ValueError("At least one AI capability is required")
    return ordered


def primary_capability(capabilities: list[AICapability]) -> AICapability:
    return "llm" if "llm" in capabilities else capabilities[0]


def normalize_capability_models(
    models: dict[AICapability, str],
    allowed: list[AICapability],
) -> dict[AICapability, str]:
    allowed_set = set(allowed)
    cleaned: dict[AICapability, str] = {}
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
    """Local request queue limits for a registered OpenAI-compatible source."""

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


class ProviderView(BaseModel):
    """Public AI provider source DTO; never includes plaintext secrets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    provider_key: str
    adapter_type: ProviderAdapterType
    endpoint: str
    capabilities: list[AICapability]
    capability_models: dict[AICapability, str]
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
    estimated_cost: float = 0.0
    currency: str = "USD"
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
    capabilities: list[AICapability]
    capability_models: dict[AICapability, str]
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

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "speech_options", _validated_speech_options(self.speech_options)
        )
        object.__setattr__(
            self, "queue", ProviderQueueSettings.model_validate(self.queue)
        )


@dataclass(frozen=True, slots=True)
class ProviderUpdateRecord:
    capability_settings: ProviderCapabilitySettings | None = None
    endpoint: str | None = None
    capabilities: list[AICapability] | None = None
    capability_models: dict[AICapability, str] | None = None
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

    def __post_init__(self) -> None:
        if self.speech_options is not None:
            object.__setattr__(
                self, "speech_options", _validated_speech_options(self.speech_options)
            )
        if self.queue is not None:
            object.__setattr__(
                self, "queue", ProviderQueueSettings.model_validate(self.queue)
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
    estimated_cost = round(sum(e.estimated_cost or 0.0 for e in entries), 6)
    currency = entries[0].currency if entries else "USD"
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
        estimated_cost=estimated_cost,
        currency=currency,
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
    models: dict[AICapability, str],
    *,
    settings: ProviderCapabilitySettings | None = None,
    queue: ProviderQueueSettings | None = None,
    existing: Any = None,
) -> str:
    # The v1 model envelope allows extension keys; legacy readers read only models.
    envelope = _json_object(existing)
    envelope.update(schema_version=1, models=models)
    if settings is not None:
        envelope["settings"] = settings.model_dump()
    if queue is not None:
        envelope["queue"] = queue.model_dump()
    return json.dumps(envelope)


def _pack_capability_settings(
    raw_models: Any, settings: ProviderCapabilitySettings
) -> str:
    envelope = _json_object(raw_models)
    envelope["settings"] = settings.model_dump()
    return json.dumps(envelope)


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


def _unpack_capability_models(raw: Any) -> dict[AICapability, str]:
    parsed = json.loads(raw) if isinstance(raw, str) else (raw or {})
    inner = parsed.get("models") if isinstance(parsed, dict) else {}
    if not isinstance(inner, dict):
        return {}
    result: dict[AICapability, str] = {}
    for cap in ALL_AI_CAPABILITIES:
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

    def __init__(self, pool: asyncpg.Pool, cipher: ChatCipher) -> None:
        self._pool = pool
        self._cipher = cipher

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
            policy_version=row["policy_version"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    _SELECT_BASE = """
        SELECT p.id, p.provider_key, p.adapter_type, p.endpoint,
               p.capabilities, p.capability_models, p.capability_speech_options, p.secret_ref_id,
               p.timeout_seconds, p.is_default, p.enabled, p.allow_fallback,
               p.fallback_order, p.capability, p.policy_version,
               p.created_at, p.updated_at,
               s.logical_ref, s.rotated_at,
               u.mode AS up_mode, u.metric AS up_metric, u.window_unit AS up_window_unit,
               u.threshold AS up_threshold,
               u.cost_per_1k_input_tokens AS up_cost_in,
               u.cost_per_1k_output_tokens AS up_cost_out,
               u.currency AS up_currency, u.version AS up_version
          FROM provider p
          LEFT JOIN secret_ref s ON s.id = p.secret_ref_id
          JOIN usage_policy u ON u.provider_id = p.id
    """

    async def list_providers(self, owner_id: UUID) -> list[ProviderView]:
        try:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(
                    self._SELECT_BASE
                    + " WHERE p.owner_id = $1 ORDER BY p.is_default DESC, p.fallback_order, p.provider_key",
                    owner_id,
                )
        except (asyncpg.PostgresError, OSError) as exc:
            raise ProviderUnavailable from exc
        return [self._row_to_view(row) for row in rows]

    async def get_provider(self, owner_id: UUID, provider_id: UUID) -> ProviderView:
        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    self._SELECT_BASE + " WHERE p.owner_id = $1 AND p.id = $2",
                    owner_id,
                    provider_id,
                )
        except (asyncpg.PostgresError, OSError) as exc:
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
            async with self._pool.acquire() as conn, conn.transaction():
                if record.is_default and "llm" in caps:
                    await conn.execute(
                        "UPDATE provider SET is_default = false, updated_at = $1 WHERE owner_id = $2 AND 'llm' = ANY(capabilities) AND is_default",
                        now,
                        owner_id,
                    )
                if record.api_key is not None and record.api_key.strip():
                    logical_ref = f"secret://provider/{record.provider_key}"
                    cipher_bytes, key_version = self._cipher.encrypt(
                        record.api_key.strip(), _secret_binding(owner_id, logical_ref)
                    )
                    secret_id = uuid4()
                    await conn.execute(
                        """
                        INSERT INTO secret_ref (id, owner_id, logical_ref, key_version, secret_cipher, rotated_at)
                        VALUES ($1, $2, $3, $4, $5, $6)
                        """,
                        secret_id,
                        owner_id,
                        logical_ref,
                        key_version,
                        cipher_bytes,
                        now,
                    )
                await conn.execute(
                    """
                    INSERT INTO provider (
                        id, owner_id, kind, provider_key, adapter_type, endpoint,
                        model_or_voice, capabilities, capability_models,
                        capability_speech_options,
                        secret_ref_id, key_scope_hash,
                        max_concurrent_requests, capability, timeout_seconds,
                        is_default, enabled, allow_fallback, fallback_order,
                        policy_version, created_at, updated_at
                    ) VALUES (
                        $1, $2, $3, $4, $5, $6,
                        $7, $8::text[], $9::jsonb,
                        $10::jsonb,
                        $11, $12,
                        1, $13::jsonb, $14,
                        $15, $16, $17, $18,
                        1, $19, $19
                    )
                    """,
                    provider_id,
                    owner_id,
                    kind,
                    record.provider_key,
                    record.adapter_type,
                    record.endpoint,
                    cap_models.get("llm"),
                    caps,
                    _pack_capability_models(cap_models, queue=record.queue),
                    record.speech_options.model_dump_json(),
                    secret_id,
                    record.key_scope_hash,
                    ProviderCapabilityView().model_dump_json(exclude={"settings"}),
                    record.timeout_seconds,
                    record.is_default,
                    record.enabled,
                    record.allow_fallback,
                    record.fallback_order,
                    now,
                )
                up = record.usage_policy
                await conn.execute(
                    """
                    INSERT INTO usage_policy (
                        provider_id, metric, window_unit, mode, threshold,
                        cost_per_1k_input_tokens, cost_per_1k_output_tokens, currency, version
                    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 1)
                    """,
                    provider_id,
                    up.metric,
                    up.window,
                    up.mode,
                    up.threshold,
                    up.cost_per_1k_input_tokens,
                    up.cost_per_1k_output_tokens,
                    up.currency,
                )
        except asyncpg.UniqueViolationError as exc:
            constraint = str(getattr(exc, "constraint_name", "") or "")
            if "key_scope" in constraint:
                raise ProviderConflict(
                    "duplicate_key_scope",
                    "Duplicate LLM key scope is blocked to enforce single-request concurrency",
                ) from exc
            raise ProviderConflict(
                "duplicate_provider_key", "Provider key already exists"
            ) from exc
        except (asyncpg.PostgresError, OSError) as exc:
            raise ProviderUnavailable from exc
        return await self.get_provider(owner_id, provider_id)

    async def update_provider(
        self, owner_id: UUID, provider_id: UUID, record: ProviderUpdateRecord
    ) -> ProviderView:
        now = datetime.now(UTC)
        try:
            async with self._pool.acquire() as conn, conn.transaction():
                current = await conn.fetchrow(
                    """
                    SELECT id, provider_key, endpoint, capabilities, capability_models, capability,
                           secret_ref_id, key_scope_hash, timeout_seconds, is_default,
                           enabled, allow_fallback, fallback_order, policy_version
                      FROM provider
                     WHERE owner_id = $1 AND id = $2
                     FOR UPDATE
                    """,
                    owner_id,
                    provider_id,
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
                    await conn.execute(
                        "UPDATE provider SET is_default = false, updated_at = $1 WHERE owner_id = $2 AND 'llm' = ANY(capabilities) AND id <> $3 AND is_default",
                        now,
                        owner_id,
                        provider_id,
                    )

                secret_ref_id = current["secret_ref_id"]
                if record.clear_secret and secret_ref_id is not None:
                    await conn.execute(
                        "UPDATE provider SET secret_ref_id = NULL WHERE id = $1",
                        provider_id,
                    )
                    await conn.execute(
                        "DELETE FROM secret_ref WHERE id = $1", secret_ref_id
                    )
                    secret_ref_id = None
                elif record.api_key is not None and record.api_key.strip():
                    logical_ref = f"secret://provider/{current['provider_key']}"
                    cipher_bytes, key_version = self._cipher.encrypt(
                        record.api_key.strip(), _secret_binding(owner_id, logical_ref)
                    )
                    if secret_ref_id is not None:
                        await conn.execute(
                            """
                            UPDATE secret_ref
                               SET key_version = $1, secret_cipher = $2, rotated_at = $3
                             WHERE id = $4
                            """,
                            key_version,
                            cipher_bytes,
                            now,
                            secret_ref_id,
                        )
                    else:
                        secret_ref_id = uuid4()
                        await conn.execute(
                            """
                            INSERT INTO secret_ref (id, owner_id, logical_ref, key_version, secret_cipher, rotated_at)
                            VALUES ($1, $2, $3, $4, $5, $6)
                            """,
                            secret_ref_id,
                            owner_id,
                            logical_ref,
                            key_version,
                            cipher_bytes,
                            now,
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
                await conn.execute(
                    """
                    UPDATE provider
                       SET kind = $1,
                           endpoint = $2,
                           model_or_voice = $3,
                           capabilities = $4::text[],
                           capability_models = $5::jsonb,
                           capability = capability - 'settings',
                           secret_ref_id = $6,
                           key_scope_hash = $7,
                           timeout_seconds = $8,
                           is_default = $9,
                           enabled = $10,
                           allow_fallback = $11,
                           fallback_order = $12,
                           policy_version = policy_version + 1,
                           updated_at = $13
                     WHERE owner_id = $14 AND id = $15
                    """,
                    kind,
                    record.endpoint
                    if record.endpoint is not None
                    else current["endpoint"],
                    new_models.get("llm"),
                    new_caps,
                    _pack_capability_models(
                        new_models,
                        settings=settings,
                        queue=queue,
                        existing=current["capability_models"],
                    ),
                    secret_ref_id,
                    new_scope,
                    record.timeout_seconds
                    if record.timeout_seconds is not None
                    else current["timeout_seconds"],
                    new_default,
                    record.enabled
                    if record.enabled is not None
                    else current["enabled"],
                    record.allow_fallback
                    if record.allow_fallback is not None
                    else current["allow_fallback"],
                    record.fallback_order
                    if record.fallback_order is not None
                    else current["fallback_order"],
                    now,
                    owner_id,
                    provider_id,
                )
                if record.speech_options is not None:
                    await conn.execute(
                        "UPDATE provider SET capability_speech_options = $1::jsonb WHERE id = $2 AND owner_id = $3",
                        record.speech_options.model_dump_json(),
                        provider_id,
                        owner_id,
                    )
                if record.usage_policy is not None:
                    up = record.usage_policy
                    await conn.execute(
                        """
                        UPDATE usage_policy
                           SET metric = $1, window_unit = $2, mode = $3, threshold = $4,
                               cost_per_1k_input_tokens = $5, cost_per_1k_output_tokens = $6,
                               currency = $7, version = version + 1
                         WHERE provider_id = $8
                        """,
                        up.metric,
                        up.window,
                        up.mode,
                        up.threshold,
                        up.cost_per_1k_input_tokens,
                        up.cost_per_1k_output_tokens,
                        up.currency,
                        provider_id,
                    )
        except ProviderNotFound:
            raise
        except asyncpg.UniqueViolationError as exc:
            constraint = str(getattr(exc, "constraint_name", "") or "")
            if "key_scope" in constraint:
                raise ProviderConflict(
                    "duplicate_key_scope",
                    "Duplicate LLM key scope is blocked to enforce single-request concurrency",
                ) from exc
            raise ProviderConflict(
                "duplicate_provider_key", "Provider key already exists"
            ) from exc
        except (asyncpg.PostgresError, OSError) as exc:
            raise ProviderUnavailable from exc
        return await self.get_provider(owner_id, provider_id)

    async def delete_provider(self, owner_id: UUID, provider_id: UUID) -> None:
        try:
            async with self._pool.acquire() as conn, conn.transaction():
                row = await conn.fetchrow(
                    "DELETE FROM provider WHERE owner_id = $1 AND id = $2 RETURNING secret_ref_id",
                    owner_id,
                    provider_id,
                )
                if row is None:
                    raise ProviderNotFound("Provider not found")
                if row["secret_ref_id"] is not None:
                    await conn.execute(
                        "DELETE FROM secret_ref WHERE id = $1", row["secret_ref_id"]
                    )
        except ProviderNotFound:
            raise
        except (asyncpg.PostgresError, OSError) as exc:
            raise ProviderUnavailable from exc

    async def migrate_capability_settings(self) -> int:
        """Idempotent config repair: preserve manual settings outside strict probe v1.

        The model envelope remains readable by legacy code. No schema change or
        down migration is needed; old builds do not implement manual overrides.
        """
        try:
            async with self._pool.acquire() as conn, conn.transaction():
                rows = await conn.fetch(
                    "SELECT id, capability, capability_models FROM provider WHERE capability ? 'settings' FOR UPDATE"
                )
                for row in rows:
                    capability = _stored_capability(
                        row["capability"], row["capability_models"]
                    )
                    envelope = _pack_capability_settings(
                        row["capability_models"], capability.settings
                    )
                    await conn.execute(
                        "UPDATE provider SET capability = capability - 'settings', capability_models = $1::jsonb WHERE id = $2",
                        envelope,
                        row["id"],
                    )
                return len(rows)
        except (asyncpg.PostgresError, OSError) as exc:
            raise ProviderUnavailable from exc

    async def update_capability(
        self, owner_id: UUID, provider_id: UUID, capability: ProviderCapabilityView
    ) -> ProviderView:
        try:
            async with self._pool.acquire() as conn, conn.transaction():
                current = await conn.fetchrow(
                    "SELECT capability, capability_models FROM provider WHERE owner_id = $1 AND id = $2 FOR UPDATE",
                    owner_id,
                    provider_id,
                )
                if current is None:
                    raise ProviderNotFound("Provider not found")
                settings = _stored_capability(
                    current["capability"], current["capability_models"]
                ).settings
                envelope = _pack_capability_settings(
                    current["capability_models"], settings
                )
                await conn.execute(
                    """
                    UPDATE provider
                       SET capability = $1::jsonb, updated_at = $2,
                           capability_models = $5::jsonb
                     WHERE owner_id = $3 AND id = $4
                    """,
                    capability.model_dump_json(exclude={"settings"}),
                    datetime.now(UTC),
                    owner_id,
                    provider_id,
                    envelope,
                )
        except (asyncpg.PostgresError, OSError) as exc:
            raise ProviderUnavailable from exc
        return await self.get_provider(owner_id, provider_id)

    async def read_secret(self, owner_id: UUID, provider_id: UUID) -> str | None:
        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT p.id, s.logical_ref, s.key_version, s.secret_cipher
                      FROM provider p
                      LEFT JOIN secret_ref s ON s.id = p.secret_ref_id
                     WHERE p.owner_id = $1 AND p.id = $2
                    """,
                    owner_id,
                    provider_id,
                )
        except (asyncpg.PostgresError, OSError) as exc:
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
            async with self._pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO usage_ledger (
                        id, owner_id, provider_id, provider_key, request_id, model,
                        outcome, error_code, prompt_tokens, completion_tokens,
                        total_tokens, measured, latency_ms, ttft_ms,
                        estimated_cost, currency, soft_limit_warning, occurred_at
                    ) VALUES (
                        $1, $2, $3, $4, $5, $6,
                        $7, $8, $9, $10,
                        $11, $12, $13, $14,
                        $15, $16, $17, $18
                    )
                    """,
                    entry_id,
                    owner_id,
                    record.provider_id,
                    record.provider_key,
                    record.request_id,
                    record.model,
                    record.outcome,
                    record.error_code,
                    record.prompt_tokens,
                    record.completion_tokens,
                    record.total_tokens,
                    record.measured,
                    record.latency_ms,
                    record.ttft_ms,
                    record.estimated_cost,
                    record.currency,
                    record.soft_limit_warning,
                    record.occurred_at,
                )
        except (asyncpg.PostgresError, OSError) as exc:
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
            "requests": "COUNT(*)::double precision",
            "tokens": "COALESCE(SUM(total_tokens), 0)::double precision",
            "cost": "COALESCE(SUM(COALESCE(estimated_cost, 0)), 0)::double precision",
        }[metric]
        try:
            async with self._pool.acquire() as conn:
                val = await conn.fetchval(
                    f"""
                    SELECT {expr}
                      FROM usage_ledger
                     WHERE owner_id = $1
                       AND provider_id = $2
                       AND occurred_at >= $3
                       AND outcome <> 'quota_blocked'
                    """,
                    owner_id,
                    provider_id,
                    since,
                )
        except (asyncpg.PostgresError, OSError) as exc:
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
        try:
            async with self._pool.acquire() as conn:
                agg = await conn.fetchrow(
                    """
                    SELECT COUNT(*) AS total_requests,
                           COUNT(*) FILTER (WHERE outcome = 'succeeded') AS succeeded_count,
                           COUNT(*) FILTER (WHERE outcome = 'rate_limited') AS rate_limited_count,
                           COUNT(*) FILTER (WHERE outcome = 'timeout') AS timeout_count,
                           COUNT(*) FILTER (WHERE outcome = 'quota_blocked') AS quota_blocked_count,
                           COUNT(*) FILTER (
                               WHERE outcome NOT IN (
                                   'succeeded', 'cancelled', 'rate_limited', 'timeout', 'quota_blocked'
                               )
                           ) AS failed_count,
                           COALESCE(SUM(total_tokens) FILTER (WHERE measured), 0) AS measured_tokens,
                           COALESCE(SUM(total_tokens) FILTER (WHERE NOT measured), 0) AS estimated_tokens,
                           COALESCE(SUM(COALESCE(estimated_cost, 0)), 0)::double precision AS estimated_cost,
                           COALESCE(MAX(currency), 'USD') AS currency
                      FROM usage_ledger
                     WHERE owner_id = $1
                       AND ($2::uuid IS NULL OR provider_id = $2)
                    """,
                    owner_id,
                    provider_id,
                )
                rows = await conn.fetch(
                    """
                    SELECT id, provider_id, provider_key, request_id, model,
                           outcome, error_code, prompt_tokens, completion_tokens,
                           total_tokens, measured, latency_ms, ttft_ms,
                           estimated_cost, currency, soft_limit_warning, occurred_at
                      FROM usage_ledger
                     WHERE owner_id = $1
                       AND ($2::uuid IS NULL OR provider_id = $2)
                       AND ($3::timestamptz IS NULL OR occurred_at < $3)
                     ORDER BY occurred_at DESC
                     LIMIT $4
                    """,
                    owner_id,
                    provider_id,
                    before,
                    limit + 1,
                )
        except (asyncpg.PostgresError, OSError) as exc:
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
            )
            for row in rows[:limit]
        ]
        next_cursor = entries[-1].occurred_at if len(rows) > limit and entries else None
        return UsageSummary(
            total_requests=int(agg["total_requests"]) if agg else 0,
            succeeded_count=int(agg["succeeded_count"]) if agg else 0,
            failed_count=int(agg["failed_count"]) if agg else 0,
            rate_limited_count=int(agg["rate_limited_count"]) if agg else 0,
            timeout_count=int(agg["timeout_count"]) if agg else 0,
            quota_blocked_count=int(agg["quota_blocked_count"]) if agg else 0,
            measured_tokens=int(agg["measured_tokens"]) if agg else 0,
            estimated_tokens=int(agg["estimated_tokens"]) if agg else 0,
            estimated_cost=round(float(agg["estimated_cost"]), 6) if agg else 0.0,
            currency=str(agg["currency"]) if agg else "USD",
            recent=entries,
            next_cursor=next_cursor,
        )

    async def append_audit(self, owner_id: UUID, event: ProviderAuditEvent) -> None:
        try:
            async with self._pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO provider_audit (event_id, owner_id, provider_id, action, occurred_at, record)
                    VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                    """,
                    event.event_id,
                    owner_id,
                    event.provider_id,
                    event.action,
                    event.occurred_at,
                    event.model_dump_json(),
                )
        except (asyncpg.PostgresError, OSError) as exc:
            raise ProviderUnavailable from exc

    async def list_audit(
        self, owner_id: UUID, *, limit: int = 50
    ) -> list[ProviderAuditEvent]:
        try:
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT record
                      FROM provider_audit
                     WHERE owner_id = $1
                     ORDER BY occurred_at DESC
                     LIMIT $2
                    """,
                    owner_id,
                    limit,
                )
        except (asyncpg.PostgresError, OSError) as exc:
            raise ProviderUnavailable from exc
        return [
            ProviderAuditEvent.model_validate(
                json.loads(r["record"]) if isinstance(r["record"], str) else r["record"]
            )
            for r in rows
        ]
