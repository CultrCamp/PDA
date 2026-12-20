"""Service layer for server-side Provider management, capability tests, slot recovery, and audit."""

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx2

from pda_agent_runtime.llm_slot import LLMSlotStore, LLMSlotUnavailable
from pda_agent_runtime.provider_router import compute_key_scope_hash
from pda_persistence.providers import (
    ProviderAdapterType,
    ProviderAuditEvent,
    ProviderCapabilityView,
    ProviderCreateRecord,
    ProviderKind,
    ProviderRepository,
    ProviderUpdateRecord,
    ProviderView,
    SlotStatusView,
    TestStatus,
    UsagePolicyConfig,
    UsageSummary,
)
from pda_providers.llm import LLMProviderError, classify_llm_error
from pda_providers.openai_compatible import (
    OpenAICompatibleConfig,
    OpenAICompatibleLLMProvider,
    validate_provider_endpoint,
)


@dataclass(frozen=True, slots=True)
class ProviderAPISettings:
    allowed_local_hosts: tuple[str, ...] = ()
    slot_root: Path | None = None


@dataclass(frozen=True, slots=True)
class ProviderTestResult:
    provider_id: UUID
    status: TestStatus
    models: list[str]
    supports_streaming: bool
    supports_remote_cancel: bool
    supports_usage_reporting: bool
    latency_ms: int
    error_code: str | None
    tested_at: datetime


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

    @property
    def allowed_local_hosts(self) -> list[str]:
        return list(self._settings.allowed_local_hosts)

    async def list_providers(self, owner_id: UUID) -> list[ProviderView]:
        return await self._repo.list_providers(owner_id)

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
        kind: ProviderKind,
        provider_key: str,
        adapter_type: ProviderAdapterType,
        endpoint: str,
        model_or_voice: str | None,
        api_key: str | None,
        timeout_seconds: float,
        is_default: bool,
        enabled: bool,
        allow_fallback: bool,
        fallback_order: int,
        usage_policy: UsagePolicyConfig,
        trace_id: UUID,
    ) -> ProviderView:
        allowed = frozenset(self._settings.allowed_local_hosts)
        normalized_endpoint = validate_provider_endpoint(
            endpoint, allowed_local_hosts=allowed
        )
        secret_clean = api_key.strip() if api_key else None
        key_scope_hash = (
            compute_key_scope_hash(normalized_endpoint, secret_clean)
            if kind == "llm"
            else None
        )
        created = await self._repo.create_provider(
            owner_id,
            ProviderCreateRecord(
                kind=kind,
                provider_key=provider_key,
                adapter_type=adapter_type,
                endpoint=normalized_endpoint,
                model_or_voice=model_or_voice or None,
                api_key=secret_clean,
                key_scope_hash=key_scope_hash,
                timeout_seconds=timeout_seconds,
                is_default=is_default,
                enabled=enabled,
                allow_fallback=allow_fallback,
                fallback_order=fallback_order,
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
                    "kind": created.kind,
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
        model_or_voice: str | None,
        clear_model: bool,
        api_key: str | None,
        clear_secret: bool,
        timeout_seconds: float | None,
        is_default: bool | None,
        enabled: bool | None,
        allow_fallback: bool | None,
        fallback_order: int | None,
        usage_policy: UsagePolicyConfig | None,
        trace_id: UUID,
    ) -> ProviderView:
        existing = await self._repo.get_provider(owner_id, provider_id)
        allowed = frozenset(self._settings.allowed_local_hosts)
        normalized_endpoint = (
            validate_provider_endpoint(endpoint, allowed_local_hosts=allowed)
            if endpoint is not None
            else existing.endpoint
        )
        update_scope = False
        new_scope: str | None = None
        if existing.kind == "llm" and (
            endpoint is not None or api_key is not None or clear_secret
        ):
            update_scope = True
            if clear_secret:
                effective_secret = None
            elif api_key is not None:
                effective_secret = api_key.strip() or None
            else:
                effective_secret = await self._repo.read_secret(owner_id, provider_id)
            new_scope = compute_key_scope_hash(normalized_endpoint, effective_secret)

        updated = await self._repo.update_provider(
            owner_id,
            provider_id,
            ProviderUpdateRecord(
                endpoint=normalized_endpoint if endpoint is not None else None,
                model_or_voice=model_or_voice,
                clear_model=clear_model,
                api_key=api_key,
                clear_secret=clear_secret,
                key_scope_hash=new_scope,
                update_key_scope_hash=update_scope,
                timeout_seconds=timeout_seconds,
                is_default=is_default,
                enabled=enabled,
                allow_fallback=allow_fallback,
                fallback_order=fallback_order,
                usage_policy=usage_policy,
            ),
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
        started = time.monotonic()
        tested_at = datetime.now(UTC)

        if item.kind != "llm" or item.adapter_type == "unimplemented":
            latency = int((time.monotonic() - started) * 1000)
            capability = ProviderCapabilityView(
                text_models=[],
                supports_streaming=False,
                supports_remote_cancel=False,
                supports_usage_reporting=False,
                last_tested_at=tested_at,
                last_test_status="unsupported",
                last_test_error_code="adapter_not_implemented",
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
                    outcome="unsupported",
                    error_code="adapter_not_implemented",
                    trace_id=trace_id,
                    metadata={"kind": item.kind, "latency_ms": latency},
                ),
            )
            return ProviderTestResult(
                provider_id=provider_id,
                status="unsupported",
                models=[],
                supports_streaming=False,
                supports_remote_cancel=False,
                supports_usage_reporting=False,
                latency_ms=latency,
                error_code="adapter_not_implemented",
                tested_at=tested_at,
            )

        status: TestStatus = "ok"
        error_code: str | None = None
        models: list[str] = []
        supports_streaming = False
        supports_remote_cancel = False
        supports_usage_reporting = False

        try:
            secret = await self._repo.read_secret(owner_id, provider_id)
            allowed = frozenset(self._settings.allowed_local_hosts)
            adapter = OpenAICompatibleLLMProvider(
                OpenAICompatibleConfig(
                    base_url=item.endpoint,
                    timeout_seconds=min(item.timeout_seconds, 15.0),
                    connect_timeout_seconds=min(item.timeout_seconds, 10.0),
                    allowed_local_hosts=allowed,
                ),
                api_key_supplier=lambda s=secret: s,
                transport=self._transport,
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
        return ProviderTestResult(
            provider_id=provider_id,
            status=status,
            models=models,
            supports_streaming=supports_streaming,
            supports_remote_cancel=supports_remote_cancel,
            supports_usage_reporting=supports_usage_reporting,
            latency_ms=latency,
            error_code=error_code,
            tested_at=tested_at,
        )

    def _slot_dir(self, provider_id: UUID) -> Path | None:
        if self._settings.slot_root is None:
            return None
        return self._settings.slot_root / str(provider_id)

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
