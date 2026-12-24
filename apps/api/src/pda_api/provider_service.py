"""Service layer for server-side unified AI Provider sources, capability tests, slot recovery, and audit."""

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx2

from pda_agent_runtime.llm_slot import LLMSlotStore, LLMSlotUnavailable
from pda_agent_runtime.provider_router import compute_key_scope_hash
from pda_persistence.providers import (
    IMPLEMENTED_CAPABILITIES,
    AICapability,
    ProviderAdapterType,
    ProviderAuditEvent,
    ProviderCapabilitySettings,
    ProviderCapabilityView,
    ProviderConflict,
    ProviderCreateRecord,
    ProviderQueueSettings,
    ProviderRepository,
    ProviderSpeechOptions,
    ProviderUnavailable,
    ProviderUpdateRecord,
    ProviderView,
    SlotStatusView,
    TestStatus,
    UsagePolicyConfig,
    UsageSummary,
    normalize_capabilities,
)
from pda_providers.adapters import AdapterContext, get_adapter
from pda_providers.connection import ProviderConnectionConfig
from pda_providers.llm import (
    LLMEndpointBlocked,
    LLMProviderError,
    classify_llm_error,
)
from pda_providers.openai_compatible import (
    validate_provider_endpoint,
)
from pda_providers.request_queues import discard_request_queue, request_queue_for_source
from pda_providers.speech import SpeechProviderError
from pda_providers.typecast_speech import TypeCastTTSProvider

_SPEECH_TEST_ERROR_CODES = {
    "authentication": "auth_failed",
    "rate_limit": "rate_limited",
    "timeout": "timeout",
    "endpoint_blocked": "endpoint_blocked",
    "quota_exhausted": "provider_error",
}


@dataclass(frozen=True, slots=True)
class ProviderAPISettings:
    slot_root: Path | None = None


@dataclass(frozen=True, slots=True)
class ProviderTestResult:
    provider_id: UUID
    status: TestStatus
    models: list[str]
    implemented_capabilities: list[AICapability]
    supports_streaming: bool
    supports_remote_cancel: bool
    supports_usage_reporting: bool
    latency_ms: int
    error_code: str | None
    tested_at: datetime
    voices: list[str] = field(default_factory=list)


class ProviderService:
    """Enforce provider policy, SSRF/key-scope guards, slot inspection, and append-only auditing."""

    def __init__(
        self,
        repository: ProviderRepository,
        *,
        settings: ProviderAPISettings,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._repo = repository
        self._settings = settings
        self._transport = transport

    async def list_providers(self, owner_id: UUID) -> list[ProviderView]:
        return await self._repo.list_providers(owner_id)

    async def queue_metric_provider_ids(self, owner_id: UUID) -> set[UUID]:
        try:
            items = await self.list_providers(owner_id)
        except ProviderUnavailable:
            return set()
        return {item.id for item in items if item.adapter_type == "openai_compatible"}

    async def usage_summary(
        self,
        owner_id: UUID,
        *,
        provider_id: UUID | None = None,
        before: datetime | None = None,
        limit: int = 50,
    ) -> UsageSummary:
        return await self._repo.usage_summary(
            owner_id, provider_id=provider_id, before=before, limit=limit
        )

    async def create_provider(
        self,
        owner_id: UUID,
        *,
        provider_key: str,
        adapter_type: ProviderAdapterType,
        endpoint: str,
        capabilities: list[AICapability],
        capability_models: dict[AICapability, str],
        api_key: str | None,
        timeout_seconds: float,
        is_default: bool,
        enabled: bool,
        allow_fallback: bool,
        fallback_order: int,
        usage_policy: UsagePolicyConfig,
        speech_options: ProviderSpeechOptions | None = None,
        queue: ProviderQueueSettings | None = None,
        trace_id: UUID,
    ) -> ProviderView:
        caps = normalize_capabilities(capabilities)
        normalized_endpoint = validate_provider_endpoint(endpoint)
        secret_clean = api_key.strip() if api_key else None
        key_scope_hash = (
            compute_key_scope_hash(normalized_endpoint, secret_clean)
            if "llm" in caps
            else None
        )
        created = await self._repo.create_provider(
            owner_id,
            ProviderCreateRecord(
                provider_key=provider_key,
                adapter_type=adapter_type,
                endpoint=normalized_endpoint,
                capabilities=caps,
                capability_models=capability_models,
                api_key=secret_clean,
                key_scope_hash=key_scope_hash,
                timeout_seconds=timeout_seconds,
                is_default=is_default,
                enabled=enabled,
                allow_fallback=allow_fallback,
                fallback_order=fallback_order,
                speech_options=speech_options or ProviderSpeechOptions(),
                queue=queue or ProviderQueueSettings(),
                usage_policy=usage_policy,
            ),
        )
        await self._repo.append_audit(
            owner_id,
            ProviderAuditEvent(
                event_id=uuid4(),
                occurred_at=datetime.now(UTC),
                actor_id=owner_id,
                provider_id=created.id,
                action="provider.created",
                outcome="succeeded",
                trace_id=trace_id,
                metadata={
                    "capabilities": ",".join(created.capabilities),
                    "adapter_type": created.adapter_type,
                    "has_secret": created.has_secret,
                },
            ),
        )
        return created

    async def update_provider(
        self,
        owner_id: UUID,
        provider_id: UUID,
        *,
        endpoint: str | None,
        capabilities: list[AICapability] | None,
        capability_models: dict[AICapability, str] | None,
        api_key: str | None,
        clear_secret: bool,
        timeout_seconds: float | None,
        is_default: bool | None,
        enabled: bool | None,
        allow_fallback: bool | None,
        fallback_order: int | None,
        usage_policy: UsagePolicyConfig | None,
        capability_settings: ProviderCapabilitySettings | None = None,
        speech_options: ProviderSpeechOptions | None = None,
        queue: ProviderQueueSettings | None = None,
        trace_id: UUID,
    ) -> ProviderView:
        existing = await self._repo.get_provider(owner_id, provider_id)
        normalized_endpoint = (
            validate_provider_endpoint(endpoint)
            if endpoint is not None
            else existing.endpoint
        )
        target_caps = (
            normalize_capabilities(capabilities)
            if capabilities is not None
            else existing.capabilities
        )
        update_scope = False
        new_scope: str | None = None
        if (
            endpoint is not None
            or api_key is not None
            or clear_secret
            or capabilities is not None
        ):
            update_scope = True
            if "llm" in target_caps:
                if clear_secret:
                    effective_secret = None
                elif api_key is not None:
                    effective_secret = api_key.strip() or None
                else:
                    effective_secret = await self._repo.read_secret(
                        owner_id, provider_id
                    )
                new_scope = compute_key_scope_hash(
                    normalized_endpoint, effective_secret
                )
            else:
                new_scope = None

        updated = await self._repo.update_provider(
            owner_id,
            provider_id,
            ProviderUpdateRecord(
                capability_settings=capability_settings,
                endpoint=normalized_endpoint if endpoint is not None else None,
                capabilities=target_caps if capabilities is not None else None,
                capability_models=capability_models,
                api_key=api_key,
                clear_secret=clear_secret,
                key_scope_hash=new_scope,
                update_key_scope_hash=update_scope,
                timeout_seconds=timeout_seconds,
                is_default=is_default,
                enabled=enabled,
                allow_fallback=allow_fallback,
                fallback_order=fallback_order,
                speech_options=speech_options,
                queue=queue,
                usage_policy=usage_policy,
            ),
        )
        if queue is not None and updated.adapter_type == "openai_compatible":
            request_queue_for_source(
                updated.id, updated.queue.to_config(), revision=updated.policy_version
            )
        await self._repo.append_audit(
            owner_id,
            ProviderAuditEvent(
                event_id=uuid4(),
                occurred_at=datetime.now(UTC),
                actor_id=owner_id,
                provider_id=updated.id,
                action="provider.updated",
                outcome="succeeded",
                trace_id=trace_id,
                metadata={
                    "policy_version": updated.policy_version,
                    "supports_streaming": updated.capability.settings.supports_streaming,
                    "supports_usage_reporting": updated.capability.settings.supports_usage_reporting,
                    "capabilities": ",".join(updated.capabilities),
                    "secret_rotated": bool(api_key and api_key.strip()),
                    "secret_cleared": clear_secret,
                },
            ),
        )
        return updated

    async def delete_provider(
        self, owner_id: UUID, provider_id: UUID, *, trace_id: UUID
    ) -> None:
        existing = await self._repo.get_provider(owner_id, provider_id)
        await self._repo.delete_provider(owner_id, provider_id)
        if existing.adapter_type == "openai_compatible":
            discard_request_queue(provider_id)
        await self._repo.append_audit(
            owner_id,
            ProviderAuditEvent(
                event_id=uuid4(),
                occurred_at=datetime.now(UTC),
                actor_id=owner_id,
                provider_id=None,
                action="provider.deleted",
                outcome="succeeded",
                trace_id=trace_id,
                metadata={
                    "deleted_provider_id": str(existing.id),
                    "provider_key": existing.provider_key,
                },
            ),
        )

    async def test_provider(
        self, owner_id: UUID, provider_id: UUID, *, trace_id: UUID
    ) -> ProviderTestResult:
        item = await self._repo.get_provider(owner_id, provider_id)
        if not item.enabled:
            raise ProviderConflict(
                "provider_disabled",
                "비활성화된 Provider는 테스트할 수 없습니다. Provider를 활성화한 뒤 다시 테스트해 주세요.",
            )
        if item.adapter_type == "typecast":
            return await self._test_typecast_provider(
                owner_id, provider_id, item, trace_id=trace_id
            )
        started = time.monotonic()
        tested_at = datetime.now(UTC)

        status: TestStatus = "ok"
        error_code: str | None = None
        models: list[str] = []
        supports_streaming = False
        supports_remote_cancel = False
        supports_usage_reporting = False

        try:
            secret = await self._repo.read_secret(owner_id, provider_id)
            adapter = get_adapter(item.adapter_type).create_llm(
                AdapterContext(
                    ProviderConnectionConfig(
                        base_url=item.endpoint,
                        timeout_seconds=min(item.timeout_seconds, 15.0),
                        connect_timeout_seconds=min(item.timeout_seconds, 10.0),
                    ),
                    api_key_supplier=lambda s=secret: s,
                    transport=self._transport,
                    request_queue=(
                        request_queue_for_source(
                            item.id,
                            item.queue.to_config(),
                            revision=item.policy_version,
                        )
                        if item.adapter_type == "openai_compatible"
                        else None
                    ),
                )
            )
            caps = await adapter.capabilities()
            models = sorted(caps.text_models)
            supports_streaming = caps.supports_streaming
            supports_remote_cancel = caps.supports_remote_cancel
            supports_usage_reporting = caps.supports_usage_reporting
        except LLMProviderError as exc:
            status = "error"
            _, error_code = classify_llm_error(exc)

        latency = int((time.monotonic() - started) * 1000)
        capability = ProviderCapabilityView(
            text_models=models,
            supports_streaming=supports_streaming,
            supports_remote_cancel=supports_remote_cancel,
            supports_usage_reporting=supports_usage_reporting,
            last_tested_at=tested_at,
            last_test_status=status,
            last_test_error_code=error_code,
            last_test_latency_ms=latency,
        )
        await self._repo.update_capability(owner_id, provider_id, capability)
        await self._repo.append_audit(
            owner_id,
            ProviderAuditEvent(
                event_id=uuid4(),
                occurred_at=tested_at,
                actor_id=owner_id,
                provider_id=provider_id,
                action="provider.tested",
                outcome=status,
                error_code=error_code,
                trace_id=trace_id,
                metadata={"models_count": len(models), "latency_ms": latency},
            ),
        )
        implemented = [
            cap for cap in item.capabilities if cap in IMPLEMENTED_CAPABILITIES
        ]
        return ProviderTestResult(
            provider_id=provider_id,
            status=status,
            models=models,
            implemented_capabilities=implemented,
            supports_streaming=supports_streaming,
            supports_remote_cancel=supports_remote_cancel,
            supports_usage_reporting=supports_usage_reporting,
            latency_ms=latency,
            error_code=error_code,
            tested_at=tested_at,
        )

    async def _test_typecast_provider(
        self,
        owner_id: UUID,
        provider_id: UUID,
        item: ProviderView,
        *,
        trace_id: UUID,
    ) -> ProviderTestResult:
        started = time.monotonic()
        tested_at = datetime.now(UTC)
        status: TestStatus = "ok"
        error_code: str | None = None
        voices: list[str] = []
        try:
            secret = await self._repo.read_secret(owner_id, provider_id)
            adapter = TypeCastTTSProvider(
                ProviderConnectionConfig(
                    base_url=item.endpoint,
                    timeout_seconds=min(item.timeout_seconds, 15.0),
                    connect_timeout_seconds=min(item.timeout_seconds, 10.0),
                ),
                item.capability_models.get("tts", ""),
                api_key_supplier=lambda s=secret: s,
                transport=self._transport,
            )
            voices = await adapter.list_voices()
        except SpeechProviderError as exc:
            status = "error"
            error_code = _SPEECH_TEST_ERROR_CODES.get(exc.code, "provider_error")
        except LLMEndpointBlocked:
            status = "error"
            error_code = "endpoint_blocked"
        except ValueError:
            status = "error"
            error_code = "provider_error"
        latency = int((time.monotonic() - started) * 1000)
        capability = ProviderCapabilityView(
            text_models=[],
            voices=voices,
            supports_streaming=True,
            supports_remote_cancel=False,
            supports_usage_reporting=False,
            last_tested_at=tested_at,
            last_test_status=status,
            last_test_error_code=error_code,
            last_test_latency_ms=latency,
        )
        await self._repo.update_capability(owner_id, provider_id, capability)
        await self._repo.append_audit(
            owner_id,
            ProviderAuditEvent(
                event_id=uuid4(),
                occurred_at=tested_at,
                actor_id=owner_id,
                provider_id=provider_id,
                action="provider.tested",
                outcome=status,
                error_code=error_code,
                trace_id=trace_id,
                metadata={
                    "voices_count": len(voices),
                    "latency_ms": latency,
                    "adapter_type": "typecast",
                },
            ),
        )
        implemented = [
            cap for cap in item.capabilities if cap in IMPLEMENTED_CAPABILITIES
        ]
        return ProviderTestResult(
            provider_id=provider_id,
            status=status,
            models=[],
            implemented_capabilities=implemented,
            supports_streaming=True,
            supports_remote_cancel=False,
            supports_usage_reporting=False,
            latency_ms=latency,
            error_code=error_code,
            tested_at=tested_at,
            voices=voices,
        )

    def _slot_dir(self, provider_id: UUID) -> Path | None:
        if self._settings.slot_root is None:
            return None
        return self._settings.slot_root / str(provider_id)

    async def inspect_llm_slots(self, owner_id: UUID) -> list[SlotStatusView]:
        """Inspect durable slots for enabled LLM providers without exposing secrets."""
        providers = await self._repo.list_providers(owner_id)
        result: list[SlotStatusView] = []
        for item in providers:
            if not item.enabled or "llm" not in item.capabilities:
                continue
            result.append(await self.inspect_slot(owner_id, item.id))
        return result

    async def inspect_slot(self, owner_id: UUID, provider_id: UUID) -> SlotStatusView:
        await self._repo.get_provider(owner_id, provider_id)
        directory = self._slot_dir(provider_id)
        if directory is None or not (directory / "slot.sqlite3").is_file():
            return SlotStatusView(
                provider_id=provider_id, lifecycle_state="uninitialized"
            )
        try:
            state = LLMSlotStore(directory, subscription_id=provider_id).inspect()
        except LLMSlotUnavailable:
            return SlotStatusView(
                provider_id=provider_id, lifecycle_state="uninitialized"
            )
        return SlotStatusView(
            provider_id=provider_id,
            lifecycle_state=state.lifecycle_state,
            request_id=state.request_id,
            owner_epoch=state.owner_epoch,
            unknown_reason=state.unknown_reason,
            started_at=state.started_at,
            updated_at=state.updated_at,
        )

    async def operator_release_slot(
        self,
        owner_id: UUID,
        provider_id: UUID,
        *,
        request_id: UUID,
        expected_epoch: int,
        reason: str,
        trace_id: UUID,
    ) -> SlotStatusView:
        await self._repo.get_provider(owner_id, provider_id)
        directory = self._slot_dir(provider_id)
        if directory is None or not (directory / "slot.sqlite3").is_file():
            raise LLMSlotUnavailable("Slot store is uninitialized")
        released = LLMSlotStore(
            directory, subscription_id=provider_id
        ).operator_release(request_id, expected_epoch=expected_epoch, reason=reason)
        await self._repo.append_audit(
            owner_id,
            ProviderAuditEvent(
                event_id=uuid4(),
                occurred_at=datetime.now(UTC),
                actor_id=owner_id,
                provider_id=provider_id,
                action="slot.operator_released",
                outcome="succeeded",
                trace_id=trace_id,
                metadata={
                    "request_id": str(request_id),
                    "previous_epoch": expected_epoch,
                    "new_epoch": released.owner_epoch,
                    "reason": reason.strip()[:200],
                },
            ),
        )
        return SlotStatusView(
            provider_id=provider_id,
            lifecycle_state=released.lifecycle_state,
            request_id=released.request_id,
            owner_epoch=released.owner_epoch,
            unknown_reason=released.unknown_reason,
            started_at=released.started_at,
            updated_at=released.updated_at,
        )
