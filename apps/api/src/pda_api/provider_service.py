"""Service layer for server-side unified Provider sources, capability tests, slot recovery, and audit."""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2

from pda_agent_runtime.llm_slot import LLMSlotStore, LLMSlotUnavailable
from pda_agent_runtime.provider_router import compute_key_scope_hash
from pda_api.decision_runtime import (
    DecisionProviderRuntime,
    build_decision_provider_config,
    create_decision_adapter,
)
from pda_decision_providers.errors import DecisionError, DecisionErrorCode
from pda_decision_providers.metrics import DecisionMetrics
from pda_logging import (
    AuditCoordinator,
    AuditReconcileSummary,
    AuditRecord,
    InMemoryReceiptStore,
    JsonlFileReceiptStore,
    ReceiptStoreProtocol,
)
from pda_persistence.env_config import DEFAULT_LOCALE
from pda_persistence.i18n import translate_server_message
from pda_persistence.install_config import InstallProviderConfig
from pda_persistence.providers import (
    IMPLEMENTED_CAPABILITIES,
    AICapability,
    DecisionProviderOptions,
    ProviderAdapterType,
    ProviderAuditEvent,
    ProviderCapability,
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
    default_decision_options,
    is_decision_adapter_type,
    normalize_capabilities,
    resolve_decision_options,
)
from pda_providers.adapters import AdapterContext, get_adapter
from pda_providers.connection import ProviderConnectionConfig
from pda_providers.http_support import validate_provider_endpoint
from pda_providers.llm import (
    LLMEndpointBlocked,
    LLMProviderError,
    classify_llm_error,
)
from pda_providers.request_queues import discard_request_queue, request_queue_for_source
from pda_providers.speech import SpeechProviderError
from pda_security.safe_destination import (
    SafeDestinationValidator,
    UnsafeDestinationError,
)

_SPEECH_TEST_ERROR_CODES = {
    "authentication": "auth_failed",
    "rate_limit": "rate_limited",
    "timeout": "timeout",
    "endpoint_blocked": "endpoint_blocked",
    "quota_exhausted": "provider_error",
}
_DECISION_TEST_ERROR_CODES = {
    DecisionErrorCode.UNAUTHORIZED: "auth_failed",
    DecisionErrorCode.RATE_LIMITED: "rate_limited",
    DecisionErrorCode.TIMEOUT: "timeout",
    DecisionErrorCode.PROVIDER_UNAVAILABLE: "provider_error",
    DecisionErrorCode.INVALID_INPUT: "provider_error",
    DecisionErrorCode.MODEL_NOT_FOUND: "provider_error",
    DecisionErrorCode.QUEUE_FULL: "provider_error",
    DecisionErrorCode.INTERNAL_ERROR: "provider_error",
}


def _resolve_decision_options(
    adapter_type: ProviderAdapterType,
    options: DecisionProviderOptions | None,
    *,
    locale: str = DEFAULT_LOCALE,
) -> DecisionProviderOptions | None:
    if not is_decision_adapter_type(adapter_type):
        if options is not None:
            raise ProviderValidationError(
                "invalid_request",
                translate_server_message(
                    "providers.decision_options_only_for_decision", locale
                ),
            )
        return None
    resolved = resolve_decision_options(adapter_type, options)
    if adapter_type == "typesafe_systemone_v1" and resolved.evaluate_mode != "evaluate":
        raise ProviderValidationError(
            "invalid_request",
            translate_server_message("providers.systemone_evaluate_only", locale),
        )
    if resolved.auth_type == "mtls":
        for label, path in (
            ("client_cert_path", resolved.client_cert_path),
            ("client_key_path", resolved.client_key_path),
            ("ca_cert_path", resolved.ca_cert_path),
        ):
            if path and not Path(path).is_file():
                raise ProviderValidationError(
                    "invalid_request",
                    translate_server_message(
                        "providers.mtls_file_missing",
                        locale,
                        label=label,
                        path=path,
                    ),
                )
    return resolved


def _implemented_capabilities(item: ProviderView) -> list[AICapability]:
    return [
        cap
        for cap in item.capabilities
        if cap != "decision" and cap in IMPLEMENTED_CAPABILITIES
    ]


def _provider_changed_fields(
    existing: ProviderView,
    updated: ProviderView,
    *,
    api_key: str | None,
    clear_secret: bool,
) -> list[str]:
    """Return changed Provider field names only; never include values or secrets."""
    changed: list[str] = []
    if existing.endpoint != updated.endpoint:
        changed.append("endpoint")
    if existing.capabilities != updated.capabilities:
        changed.append("capabilities")
    if existing.capability_models != updated.capability_models:
        changed.append("capability_models")
    if existing.timeout_seconds != updated.timeout_seconds:
        changed.append("timeout_seconds")
    if existing.is_default != updated.is_default:
        changed.append("is_default")
    if existing.enabled != updated.enabled:
        changed.append("enabled")
    if existing.allow_fallback != updated.allow_fallback:
        changed.append("allow_fallback")
    if existing.fallback_order != updated.fallback_order:
        changed.append("fallback_order")
    if existing.capability.settings != updated.capability.settings:
        changed.append("capability_settings")
    if existing.usage_policy != updated.usage_policy:
        changed.append("usage_policy")
    if existing.speech_options != updated.speech_options:
        changed.append("speech_options")
    if existing.queue != updated.queue:
        changed.append("queue")
    if existing.decision_options != updated.decision_options:
        changed.append("decision_options")
    if api_key and api_key.strip():
        changed.append("api_key")
    if clear_secret:
        changed.append("clear_secret")
    return changed


_SLOT_AUDIT_RECEIPTS_FILE = "slot_audit_receipts.jsonl"
_AUDIT_WRITE_TIMEOUT_SECONDS = 10.0


def _owner_id_from_actor_scope(actor_scope: str) -> UUID:
    prefix = "owner:"
    if not actor_scope.startswith(prefix):
        raise ValueError("Unsupported provider audit actor scope")
    return UUID(actor_scope[len(prefix) :])


def _provider_id_from_object_ref(object_ref: str) -> UUID:
    prefix = "provider:"
    if not object_ref.startswith(prefix):
        raise ValueError("Unsupported provider audit object reference")
    return UUID(object_ref[len(prefix) :])


def _provider_audit_event(record: AuditRecord) -> tuple[UUID, ProviderAuditEvent]:
    owner_id = _owner_id_from_actor_scope(record.actor_scope)
    provider_id = _provider_id_from_object_ref(record.object_ref)
    metadata: dict[str, str | int | bool | None] = {}
    for key, value in record.metadata.items():
        if value is None or isinstance(value, (str, int, bool)):
            metadata[key] = value
        else:
            metadata[key] = str(value)
    trace_id = UUID(record.trace_id) if record.trace_id else uuid4()
    return owner_id, ProviderAuditEvent(
        event_id=UUID(record.event_id),
        occurred_at=datetime.now(UTC),
        actor_id=owner_id,
        provider_id=provider_id,
        action=record.action,
        outcome=record.outcome,
        trace_id=trace_id,
        metadata=metadata,
    )


class _ProviderAuditStore:
    """Synchronous ``AuditStoreProtocol`` adapter over the async provider repository.

    ``AuditCoordinator`` is synchronous; the coordinator runs in a worker thread
    while this adapter schedules the repository write back onto the running
    event loop. The write is deduplicated by ``event_id`` so a replay after a
    crash between the audit write and receipt bookkeeping cannot append a
    duplicate row.
    """

    def __init__(
        self,
        repository: ProviderRepository,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self._repository = repository
        self._loop = loop

    async def _write(self, record: AuditRecord) -> str:
        owner_id, event = _provider_audit_event(record)
        existing = await self._repository.list_audit(owner_id, limit=200)
        if any(item.event_id == event.event_id for item in existing):
            return record.event_id
        await self._repository.append_audit(owner_id, event)
        return record.event_id

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        del tx, dedup_key
        future = asyncio.run_coroutine_threadsafe(self._write(record), self._loop)
        try:
            return future.result(timeout=_AUDIT_WRITE_TIMEOUT_SECONDS)
        except Exception:
            future.cancel()
            raise


class ProviderValidationError(ValueError):
    """Provider settings are incompatible with the selected adapter."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ProviderAPISettings:
    slot_root: Path | None = None
    allow_private_network: bool = False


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
        decision_runtime: DecisionProviderRuntime | None = None,
        validator: SafeDestinationValidator | None = None,
        allow_private_network: bool = False,
        receipt_store: ReceiptStoreProtocol | None = None,
    ) -> None:
        self._repo = repository
        self._settings = settings
        self._transport = transport
        self._decision_runtime = decision_runtime
        self._validator = validator
        self._allow_private_network = allow_private_network
        self._receipt_store = receipt_store
        self._slot_receipt_store: ReceiptStoreProtocol | None = None

    def _slot_audit_receipt_store(self) -> ReceiptStoreProtocol:
        if self._receipt_store is not None:
            return self._receipt_store
        if self._slot_receipt_store is not None:
            return self._slot_receipt_store
        slot_root = self._settings.slot_root
        store: ReceiptStoreProtocol
        if slot_root is not None:
            try:
                store = JsonlFileReceiptStore(slot_root / _SLOT_AUDIT_RECEIPTS_FILE)
            except Exception:  # noqa: BLE001 - fallback to in-memory receipt store
                store = InMemoryReceiptStore()
        else:
            store = InMemoryReceiptStore()
        self._slot_receipt_store = store
        return store

    def _slot_audit_coordinator(self) -> AuditCoordinator:
        return AuditCoordinator(
            _ProviderAuditStore(self._repo, asyncio.get_running_loop()),
            self._slot_audit_receipt_store(),
        )

    def _decision_validator(self) -> tuple[SafeDestinationValidator, bool]:
        if self._validator is not None:
            return self._validator, self._allow_private_network
        runtime_validator = getattr(self._decision_runtime, "validator", None)
        if isinstance(runtime_validator, SafeDestinationValidator):
            runtime_allow_private = bool(
                getattr(self._decision_runtime, "allow_private_network", False)
            )
            return (
                runtime_validator,
                self._allow_private_network or runtime_allow_private,
            )
        return SafeDestinationValidator(), self._allow_private_network

    async def _validate_decision_endpoint(
        self,
        endpoint: str,
        *,
        validator: SafeDestinationValidator | None = None,
        allow_private_network: bool | None = None,
        locale: str = DEFAULT_LOCALE,
    ) -> None:
        default_validator, default_allow_private = self._decision_validator()
        active_validator = validator or default_validator
        active_allow_private = (
            default_allow_private
            if allow_private_network is None
            else allow_private_network
        )
        try:
            await active_validator.validate_url(
                endpoint, allow_private_network=active_allow_private
            )
        except UnsafeDestinationError as exc:
            if exc.code in {"dns_resolution_failed", "dns_no_addresses"}:
                raise ProviderValidationError(
                    "endpoint_unresolved",
                    translate_server_message("providers.endpoint_unresolved", locale),
                ) from exc
            raise ProviderValidationError(
                "endpoint_blocked",
                translate_server_message("providers.endpoint_blocked", locale),
            ) from exc

    async def _apply_decision_runtime(self, owner_id: UUID, item: ProviderView) -> None:
        if self._decision_runtime is None:
            return
        if not is_decision_adapter_type(item.adapter_type) or not item.enabled:
            self._decision_runtime.remove_provider(item.provider_key)
            return
        secret = await self._repo.read_secret(owner_id, item.id)
        self._decision_runtime.upsert_provider(item, secret)

    async def list_providers(self, owner_id: UUID) -> list[ProviderView]:
        return await self._repo.list_providers(owner_id)

    async def read_secret(self, owner_id: UUID, provider_id: UUID) -> str | None:
        return await self._repo.read_secret(owner_id, provider_id)

    async def queue_metric_provider_ids(self, owner_id: UUID) -> set[UUID]:
        try:
            items = await self.list_providers(owner_id)
        except ProviderUnavailable:
            return set()
        return {item.id for item in items}

    @staticmethod
    def _validate_capabilities(
        adapter_type: ProviderAdapterType,
        capabilities: list[ProviderCapability],
        *,
        locale: str = DEFAULT_LOCALE,
    ) -> None:
        if is_decision_adapter_type(adapter_type):
            if capabilities != ["decision"]:
                raise ProviderValidationError(
                    "unsupported_capability",
                    translate_server_message(
                        "providers.decision_capability_only", locale
                    ),
                )
            return
        if "decision" in capabilities:
            raise ProviderValidationError(
                "unsupported_capability",
                translate_server_message(
                    "providers.decision_capability_requires_decision_adapter",
                    locale,
                ),
            )
        adapter = get_adapter(adapter_type)
        unsupported = [
            cap
            for cap in capabilities
            if cap != "decision" and cap not in adapter.supported_capabilities
        ]
        if unsupported:
            raise ProviderValidationError(
                "unsupported_capability",
                translate_server_message(
                    "providers.unsupported_capability",
                    locale,
                    adapter_type=adapter_type,
                    capabilities=", ".join(unsupported),
                ),
            )

    @staticmethod
    def _request_queue_for(item: ProviderView):
        return request_queue_for_source(
            item.id,
            item.queue.to_config(),
            revision=item.policy_version,
        )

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
        capabilities: list[ProviderCapability],
        capability_models: dict[ProviderCapability, str],
        api_key: str | None,
        timeout_seconds: float,
        is_default: bool,
        enabled: bool,
        allow_fallback: bool,
        fallback_order: int,
        usage_policy: UsagePolicyConfig,
        speech_options: ProviderSpeechOptions | None = None,
        queue: ProviderQueueSettings | None = None,
        decision_options: DecisionProviderOptions | None = None,
        trace_id: UUID,
        locale: str = DEFAULT_LOCALE,
    ) -> ProviderView:
        caps = normalize_capabilities(capabilities)
        self._validate_capabilities(adapter_type, caps, locale=locale)
        resolved_decision = _resolve_decision_options(
            adapter_type, decision_options, locale=locale
        )
        normalized_endpoint = validate_provider_endpoint(endpoint)
        if is_decision_adapter_type(adapter_type):
            await self._validate_decision_endpoint(normalized_endpoint, locale=locale)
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
                decision_options=resolved_decision,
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
        await self._apply_decision_runtime(owner_id, created)
        return created

    async def update_provider(
        self,
        owner_id: UUID,
        provider_id: UUID,
        *,
        endpoint: str | None,
        capabilities: list[ProviderCapability] | None,
        capability_models: dict[ProviderCapability, str] | None,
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
        decision_options: DecisionProviderOptions | None = None,
        trace_id: UUID,
        locale: str = DEFAULT_LOCALE,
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
        self._validate_capabilities(existing.adapter_type, target_caps, locale=locale)
        if is_decision_adapter_type(existing.adapter_type) and (
            endpoint is not None or enabled is True
        ):
            await self._validate_decision_endpoint(normalized_endpoint, locale=locale)
        if is_decision_adapter_type(existing.adapter_type):
            if decision_options is not None:
                base_options = existing.decision_options or default_decision_options(
                    existing.adapter_type
                )
                merged_options = base_options.model_validate(
                    {
                        **base_options.model_dump(),
                        **decision_options.model_dump(exclude_unset=True),
                    }
                )
                resolved_decision = _resolve_decision_options(
                    existing.adapter_type, merged_options, locale=locale
                )
            else:
                resolved_decision = None
        else:
            if decision_options is not None:
                raise ProviderValidationError(
                    "invalid_request",
                    translate_server_message(
                        "providers.decision_options_only_for_decision", locale
                    ),
                )
            resolved_decision = None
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
                decision_options=resolved_decision,
                usage_policy=usage_policy,
            ),
        )
        if queue is not None:
            self._request_queue_for(updated)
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
                    "previous_version": existing.policy_version,
                    "changed_fields": ",".join(
                        _provider_changed_fields(
                            existing,
                            updated,
                            api_key=api_key,
                            clear_secret=clear_secret,
                        )
                    ),
                    "supports_streaming": updated.capability.settings.supports_streaming,
                    "supports_usage_reporting": updated.capability.settings.supports_usage_reporting,
                    "capabilities": ",".join(updated.capabilities),
                    "secret_rotated": bool(api_key and api_key.strip()),
                    "secret_cleared": clear_secret,
                },
            ),
        )
        await self._apply_decision_runtime(owner_id, updated)
        return updated

    async def delete_provider(
        self, owner_id: UUID, provider_id: UUID, *, trace_id: UUID
    ) -> None:
        existing = await self._repo.get_provider(owner_id, provider_id)
        await self._repo.delete_provider(owner_id, provider_id)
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
        if self._decision_runtime is not None:
            self._decision_runtime.remove_provider(existing.provider_key)

    async def test_provider(
        self,
        owner_id: UUID,
        provider_id: UUID,
        *,
        trace_id: UUID,
        locale: str = DEFAULT_LOCALE,
    ) -> ProviderTestResult:
        item = await self._repo.get_provider(owner_id, provider_id)
        if not item.enabled:
            raise ProviderConflict(
                "provider_disabled",
                translate_server_message("providers.provider_disabled", locale),
            )
        if is_decision_adapter_type(item.adapter_type):
            return await self._test_decision_provider(
                owner_id, provider_id, item, trace_id=trace_id, locale=locale
            )
        started = time.monotonic()
        tested_at = datetime.now(UTC)

        status: TestStatus = "ok"
        error_code: str | None = None
        models: list[str] = []
        voices: list[str] = []
        supports_streaming = False
        supports_remote_cancel = False
        supports_usage_reporting = False

        try:
            secret = await self._repo.read_secret(owner_id, provider_id)
            adapter = get_adapter(item.adapter_type)
            result = await adapter.test(
                AdapterContext(
                    ProviderConnectionConfig(
                        base_url=item.endpoint,
                        timeout_seconds=min(item.timeout_seconds, 15.0),
                        connect_timeout_seconds=min(item.timeout_seconds, 10.0),
                    ),
                    api_key_supplier=lambda s=secret: s,
                    transport=self._transport,
                    request_queue=self._request_queue_for(item),
                ),
                capability_models=item.capability_models,
                cached_voices=tuple(item.capability.voices),
            )
            models = result.models
            voices = result.voices
            supports_streaming = result.supports_streaming
            supports_remote_cancel = result.supports_remote_cancel
            supports_usage_reporting = result.supports_usage_reporting
        except LLMEndpointBlocked as exc:
            status = "error"
            error_code = exc.code
        except LLMProviderError as exc:
            status = "error"
            _, error_code = classify_llm_error(exc)
        except SpeechProviderError as exc:
            status = "error"
            error_code = _SPEECH_TEST_ERROR_CODES.get(exc.code, "provider_error")
        except ValueError:
            status = "error"
            error_code = "provider_error"

        latency = int((time.monotonic() - started) * 1000)
        capability = ProviderCapabilityView(
            text_models=models,
            voices=voices,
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
                metadata={
                    "models_count": len(models),
                    "voices_count": len(voices),
                    "latency_ms": latency,
                    "adapter_type": item.adapter_type,
                },
            ),
        )
        implemented = _implemented_capabilities(item)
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
            voices=voices,
        )

    async def _test_decision_provider(
        self,
        owner_id: UUID,
        provider_id: UUID,
        item: ProviderView,
        *,
        trace_id: UUID,
        locale: str = DEFAULT_LOCALE,
    ) -> ProviderTestResult:
        started = time.monotonic()
        tested_at = datetime.now(UTC)
        status: TestStatus = "ok"
        error_code: str | None = None
        validator, allow_private_network = self._decision_validator()
        try:
            secret = await self._repo.read_secret(owner_id, provider_id)
            await self._validate_decision_endpoint(
                item.endpoint,
                validator=validator,
                allow_private_network=allow_private_network,
                locale=locale,
            )
            config = build_decision_provider_config(item, secret)
            adapter = create_decision_adapter(
                config,
                metrics=DecisionMetrics(),
                transport=self._transport,
                validator=validator,
                allow_private_network=allow_private_network,
            )
            health = await adapter.health_check()
            if not health.healthy:
                status = "error"
                error_code = "provider_error"
        except ProviderValidationError as exc:
            status = "error"
            error_code = exc.code
        except DecisionError as exc:
            status = "error"
            error_code = _DECISION_TEST_ERROR_CODES.get(exc.code, "provider_error")
        latency = int((time.monotonic() - started) * 1000)
        capability = ProviderCapabilityView(
            text_models=[],
            voices=[],
            supports_streaming=False,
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
                    "adapter_type": item.adapter_type,
                    "latency_ms": latency,
                },
            ),
        )
        implemented = _implemented_capabilities(item)
        return ProviderTestResult(
            provider_id=provider_id,
            status=status,
            models=[],
            implemented_capabilities=implemented,
            supports_streaming=False,
            supports_remote_cancel=False,
            supports_usage_reporting=False,
            latency_ms=latency,
            error_code=error_code,
            tested_at=tested_at,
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
        store = LLMSlotStore(directory, subscription_id=provider_id)
        try:
            state = store.inspect()
        except LLMSlotUnavailable:
            return SlotStatusView(
                provider_id=provider_id, lifecycle_state="uninitialized"
            )
        finally:
            store.close()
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
        store = LLMSlotStore(directory, subscription_id=provider_id)
        try:
            released = store.operator_release(
                request_id, expected_epoch=expected_epoch, reason=reason
            )
        finally:
            store.close()
        audit_record = AuditRecord(
            event_id=str(uuid4()),
            domain="provider",
            action="slot.operator_released",
            actor_scope=f"owner:{owner_id}",
            object_ref=f"provider:{provider_id}",
            outcome="succeeded",
            trace_id=str(trace_id),
            request_id=str(request_id),
            metadata={
                "request_id": str(request_id),
                "previous_epoch": expected_epoch,
                "new_epoch": released.owner_epoch,
                "reason": reason.strip()[:200],
            },
        )
        dedup_key = (
            f"slot.operator_released:{provider_id}:{request_id}:{expected_epoch}"
        )
        coordinator = self._slot_audit_coordinator()
        await asyncio.to_thread(
            coordinator.record_cross_store,
            audit_record,
            dedup_key=dedup_key,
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

    async def reconcile_slot_audit_receipts(self) -> AuditReconcileSummary:
        """Retry only pending slot-audit writes without re-running slot release."""
        coordinator = self._slot_audit_coordinator()
        return await asyncio.to_thread(coordinator.reconcile_receipts)


async def _update_install_provider(
    service: ProviderService,
    owner_id: UUID,
    provider_id: UUID,
    config: InstallProviderConfig,
    *,
    trace_id: UUID,
    rotate_secret: bool,
) -> None:
    await service.update_provider(
        owner_id,
        provider_id,
        endpoint=config.endpoint,
        capabilities=list(config.capabilities),
        capability_models=dict(config.capability_models),
        api_key=config.api_key if rotate_secret else None,
        clear_secret=rotate_secret and config.api_key is None,
        timeout_seconds=config.timeout_seconds,
        is_default=config.is_default,
        enabled=config.enabled,
        allow_fallback=config.allow_fallback,
        fallback_order=config.fallback_order,
        usage_policy=config.usage_policy,
        capability_settings=config.capability_settings,
        speech_options=config.speech_options,
        queue=config.queue,
        decision_options=config.decision_options,
        trace_id=trace_id,
    )


async def apply_install_providers(
    service: ProviderService,
    owner_id: UUID,
    providers: tuple[InstallProviderConfig, ...],
    *,
    trace_id: UUID,
) -> int:
    """Create or update Provider sources from the install YAML for the owner."""
    existing = {
        item.provider_key: item for item in await service.list_providers(owner_id)
    }
    applied = 0
    for config in providers:
        current = existing.get(config.provider_key)
        if current is None:
            created = await service.create_provider(
                owner_id,
                provider_key=config.provider_key,
                adapter_type=config.adapter_type,
                endpoint=config.endpoint,
                capabilities=list(config.capabilities),
                capability_models=dict(config.capability_models),
                api_key=config.api_key,
                timeout_seconds=config.timeout_seconds,
                is_default=config.is_default,
                enabled=config.enabled,
                allow_fallback=config.allow_fallback,
                fallback_order=config.fallback_order,
                speech_options=config.speech_options,
                queue=config.queue,
                usage_policy=config.usage_policy,
                decision_options=config.decision_options,
                trace_id=trace_id,
            )
            if config.capability_settings != ProviderCapabilitySettings():
                await _update_install_provider(
                    service,
                    owner_id,
                    created.id,
                    config,
                    trace_id=trace_id,
                    rotate_secret=False,
                )
        else:
            current_secret = await service.read_secret(owner_id, current.id)
            unchanged = (
                current.endpoint == config.endpoint
                and current.capabilities == list(config.capabilities)
                and current.capability_models == dict(config.capability_models)
                and current.capability.settings == config.capability_settings
                and current_secret == config.api_key
                and current.timeout_seconds == config.timeout_seconds
                and current.is_default == config.is_default
                and current.enabled == config.enabled
                and current.allow_fallback == config.allow_fallback
                and current.fallback_order == config.fallback_order
                and current.speech_options == config.speech_options
                and current.queue == config.queue
                and current.usage_policy == config.usage_policy
                and current.decision_options == config.decision_options
            )
            if not unchanged:
                await _update_install_provider(
                    service,
                    owner_id,
                    current.id,
                    config,
                    trace_id=trace_id,
                    rotate_secret=current_secret != config.api_key,
                )
        applied += 1
    return applied
