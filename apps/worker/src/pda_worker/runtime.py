"""Server-side worker wiring for OpenAI-compatible providers, durable slots, and usage persistence."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import traceback
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx2
from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, model_validator
from sqlalchemy.exc import SQLAlchemyError

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore, LLMSlotUnavailable
from pda_agent_runtime.main_agent import MainAgent
from pda_agent_runtime.provider_router import (
    PolicyLLMRouter,
    ProviderRoute,
    UsagePolicy,
    UsageReader,
    UsageRecord,
    UsageRecorder,
    compute_key_scope_hash,
)
from pda_agent_runtime.specialist.executor import RoleExecutor
from pda_agent_runtime.specialist.tools import (
    ResultAllowlistSource,
    ToolClassSource,
    resolve_result_allowlist,
    resolve_tool_class,
    role_tool_alias,
)
from pda_agents import SPECIALIST_ROLES, AgentRole
from pda_emotion import EmotionEngine
from pda_logging import emit as emit_event
from pda_logging.content import ContentCapturePolicy
from pda_logging.redaction import classify_exception, sanitize_traceback_text
from pda_mcp.catalog import build_owner_tools
from pda_mcp.manager import MCPManager
from pda_mcp.widgets import WidgetEngine
from pda_memory import MemoryEngine, PersonalityEngine
from pda_persistence.postgres import PostgresChat
from pda_persistence.providers import (
    ProviderAdapterType,
    ProviderQueueSettings,
    ProviderRepository,
    ProviderUnavailable,
    ProviderView,
    UsagePolicyConfig,
)
from pda_providers.adapters import AdapterContext, get_adapter
from pda_providers.capture import ContextCaptureWriter
from pda_providers.connection import ProviderConnectionConfig
from pda_providers.llm import LLMEndpointBlocked
from pda_providers.request_queues import request_queue_for_source
from pda_providers.vision import (
    UnsupportedVisionModel,
    VisionProvider,
    VisionProviderError,
)
from pda_scheduler import Priority, PriorityJobScheduler
from pda_security.service import ToolService
from pda_security.tools import RegisteredTool, ToolRegistry
from pda_worker.chat import ChatWorker, FrameContextResolver
from pda_worker.proactive import ProactiveRuntime, ProactiveSpecialistExecutor
from pda_worker.reconciler import SlotReconciler
from pda_worker.specialist import (
    AgentRunRecorder,
    SpecialistExecutor,
    SpecialistWorker,
    run_sync,
)

BUNDLE_FAILURE_THRESHOLD = 3


def _emit_worker_lifecycle(event: str) -> None:
    """Emit a safe worker lifecycle event without identifiers or paths."""

    try:
        emit_event(
            "worker",
            event,
            level="info",
            message="",
            outcome="ok",
            fields={},
        )
    except Exception:  # noqa: BLE001 - lifecycle logging must never break worker
        return


def _bundle_failure_reason(exc: Exception) -> str:
    if isinstance(exc, LLMSlotUnavailable):
        return "slot_unavailable"
    if isinstance(exc, LLMEndpointBlocked):
        return "endpoint_blocked"
    if isinstance(exc, ProviderUnavailable):
        return "provider_unavailable"
    if isinstance(exc, SQLAlchemyError):
        return "database_error"
    if isinstance(exc, OSError):
        return "os_error"
    return "bundle_error"


def _bundle_failure_code(exc: Exception) -> str:
    if isinstance(exc, LLMEndpointBlocked):
        return "endpoint_blocked"
    return "provider_unavailable"


def _next_bundle_failure(
    failures: dict[UUID, int], owner_id: UUID, exc: Exception
) -> tuple[int, bool]:
    count = failures.get(owner_id, 0) + 1
    failures[owner_id] = count
    persistent = (
        isinstance(exc, LLMEndpointBlocked) or count >= BUNDLE_FAILURE_THRESHOLD
    )
    return count, persistent


async def _record_worker_blocked(chat_store: PostgresChat) -> None:
    worker_id = uuid4()
    async with chat_store.worker_lock() as acquired:
        if not acquired:
            return
        await chat_store.record_worker_heartbeat(worker_id, "blocked")


async def _fail_pending_turns(
    chat_store: PostgresChat, owner_id: UUID, *, code: str
) -> bool:
    """Fail queued turns under a blocked heartbeat until the queue is empty."""
    worker_id = uuid4()
    async with chat_store.worker_lock() as acquired:
        if not acquired:
            return False
        await chat_store.record_worker_heartbeat(worker_id, "blocked")
        failed = False
        while True:
            claim = await chat_store.claim(owner_id, worker_id)
            if claim is None:
                break
            await chat_store.finish(claim, "chat.failed", code=code)
            logging.getLogger(__name__).warning(
                "chat_failed code=%s trace_id=%s job_id=%s",
                code,
                claim.turn.trace_id,
                claim.turn.id,
            )
            failed = True
        return failed


class ProviderRuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    provider_id: UUID
    provider_key: str
    adapter_type: ProviderAdapterType = "openai_compatible"
    base_url: str
    model: str
    api_key_ref: Path | None = None
    slot_directory: Path
    timeout_seconds: PositiveFloat = 60.0
    connect_timeout_seconds: PositiveFloat = 10.0
    max_concurrent_requests: Literal[1] = 1
    queue: ProviderQueueSettings = Field(default_factory=ProviderQueueSettings)
    include_stream_usage: bool = True
    usage_policy: UsagePolicyConfig = Field(default_factory=UsagePolicyConfig)
    enabled: bool = True

    @model_validator(mode="after")
    def _validate_fields(self) -> ProviderRuntimeConfig:
        if not self.provider_key.strip():
            raise ValueError("provider_key is required")
        if not self.model.strip():
            raise ValueError("model is required")
        return self


class WorkerLLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    primary: ProviderRuntimeConfig
    fallback: tuple[ProviderRuntimeConfig, ...] = ()
    allow_fallback: bool = False


def _read_secret(path: Path | None) -> str | None:
    if path is None:
        return None
    text = path.read_text(encoding="utf-8").strip()
    return text or None


def _to_runtime_policy(cfg: UsagePolicyConfig) -> UsagePolicy:
    return UsagePolicy(
        mode=cfg.mode,
        metric=cfg.metric,
        window=cfg.window,
        threshold=cfg.threshold,
        cost_per_1k_input_tokens=cfg.cost_per_1k_input_tokens,
        cost_per_1k_output_tokens=cfg.cost_per_1k_output_tokens,
        currency=cfg.currency,
        version=cfg.version,
    )


def build_worker_router(
    config: WorkerLLMConfig,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    usage_reader: UsageReader | None = None,
    usage_recorder: UsageRecorder | None = None,
    capture_writer: ContextCaptureWriter | None = None,
) -> PolicyLLMRouter:
    routes: list[ProviderRoute] = []
    for item in (config.primary, *config.fallback):
        secret_path = item.api_key_ref
        provider = get_adapter(item.adapter_type).create_llm(
            AdapterContext(
                ProviderConnectionConfig(
                    base_url=item.base_url,
                    timeout_seconds=item.timeout_seconds,
                    connect_timeout_seconds=item.connect_timeout_seconds,
                    include_stream_usage=item.include_stream_usage,
                    queue=item.queue.to_config(),
                ),
                api_key_supplier=lambda p=secret_path: _read_secret(p),
                transport=transport,
            )
        )
        slot_store = LLMSlotStore(item.slot_directory, subscription_id=item.provider_id)
        gateway = LLMGateway(
            provider,
            slot_store=slot_store,
            timeout_seconds=item.timeout_seconds,
            capture=capture_writer,
            provider_id=item.provider_id,
            provider_key=item.provider_key,
        )
        routes.append(
            ProviderRoute(
                provider_id=item.provider_id,
                provider_key=item.provider_key,
                model=item.model,
                key_scope_hash=compute_key_scope_hash(
                    item.base_url, _read_secret(secret_path)
                ),
                gateway=gateway,
                policy=_to_runtime_policy(item.usage_policy),
                enabled=item.enabled,
            )
        )
    return PolicyLLMRouter(
        routes,
        allow_fallback=config.allow_fallback,
        usage_reader=usage_reader,
        usage_recorder=usage_recorder,
    )


def build_chat_worker(
    store: PostgresChat,
    owner_id: UUID,
    config: WorkerLLMConfig,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    usage_reader: UsageReader | None = None,
    usage_recorder: UsageRecorder | None = None,
    emotion: EmotionEngine | None = None,
    memory: MemoryEngine | None = None,
    personality: PersonalityEngine | None = None,
    widget_engine: WidgetEngine | None = None,
    tool_service: ToolService | None = None,
    mcp_manager: MCPManager | None = None,
    vision: VisionProvider | None = None,
    vision_model: str = "",
    frame_context: FrameContextResolver | None = None,
    principal_mode: Literal["enforce", "disabled"] = "enforce",
    chat_logging: bool = False,
    content_policy: ContentCapturePolicy | None = None,
    capture_writer: ContextCaptureWriter | None = None,
    result_allowlists: Mapping[str, Collection[str] | None] | None = None,
) -> ChatWorker:
    router = build_worker_router(
        config,
        transport=transport,
        usage_reader=usage_reader,
        usage_recorder=usage_recorder,
        capture_writer=capture_writer,
    )
    return ChatWorker(
        store,
        MainAgent(router, config.primary.model),
        owner_id,
        emotion=emotion,
        memory=memory,
        personality=personality,
        widget_engine=widget_engine,
        tool_service=tool_service,
        mcp_manager=mcp_manager,
        vision=vision,
        vision_model=vision_model,
        frame_context=frame_context,
        principal_mode=principal_mode,
        chat_logging=chat_logging,
        content_policy=content_policy,
        result_allowlists=result_allowlists,
    )


async def build_vision_from_provider_store(
    provider_store: ProviderRepository,
    owner_id: UUID,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    connect_timeout_seconds: float = 10.0,
) -> tuple[VisionProvider, str] | None:
    """Resolve the first enabled provider with an independent vision capability."""
    try:
        items = await provider_store.list_providers(owner_id)
    except Exception:  # noqa: BLE001 - vision is optional; chat continues without it.
        return None
    candidates = [
        item
        for item in items
        if item.enabled
        and "vision" in item.capabilities
        and item.capability_models.get("vision")
    ]
    candidates.sort(
        key=lambda item: (not item.is_default, item.fallback_order, item.id)
    )
    for item in candidates:
        model = item.capability_models["vision"]
        try:
            secret = await provider_store.read_secret(owner_id, item.id)
            provider = get_adapter(item.adapter_type).create_vision(
                AdapterContext(
                    ProviderConnectionConfig(
                        base_url=item.endpoint,
                        timeout_seconds=item.timeout_seconds,
                        connect_timeout_seconds=connect_timeout_seconds,
                    ),
                    api_key_supplier=lambda value=secret: value,
                    transport=transport,
                    request_queue=request_queue_for_source(
                        item.id,
                        item.queue.to_config(),
                        revision=item.policy_version,
                    ),
                ),
                model,
            )
        except (
            UnsupportedVisionModel,
            VisionProviderError,
            ValueError,
            LookupError,
            RuntimeError,
        ):
            continue
        return provider, model
    return None


@dataclass(slots=True)
class LLMBundle:
    """Shared router, durable slot stores, model, and config signature for one owner."""

    router: PolicyLLMRouter
    slot_stores: tuple[LLMSlotStore, ...]
    model: str
    signature: str

    async def aclose(self) -> None:
        for slot_store in self.slot_stores:
            await asyncio.to_thread(slot_store.close)


def _bundle_signature(
    llm_items: list[ProviderView],
    key_scope_hashes: list[str],
) -> str:
    material = [
        {
            "provider_id": str(item.id),
            "provider_key": item.provider_key,
            "adapter_type": item.adapter_type,
            "endpoint": item.endpoint,
            "model": item.capability_models["llm"],
            "key_scope_hash": key_scope_hash,
            "timeout_seconds": item.timeout_seconds,
            "policy_version": item.policy_version,
            "allow_fallback": item.allow_fallback,
            "usage_policy": item.usage_policy.model_dump(mode="json"),
        }
        for item, key_scope_hash in zip(llm_items, key_scope_hashes, strict=True)
    ]
    encoded = json.dumps(
        material,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


async def build_llm_bundle_from_provider_store(
    provider_store: ProviderRepository,
    owner_id: UUID,
    *,
    slot_root: Path,
    transport: httpx2.AsyncBaseTransport | None = None,
    initialize_missing_slots: bool = False,
    connect_timeout_seconds: float = 10.0,
    include_stream_usage: bool = True,
    capture_writer: ContextCaptureWriter | None = None,
) -> LLMBundle:
    """Build a shared policy-checked router and its durable slot stores."""
    items = await provider_store.list_providers(owner_id)
    llm_items = [
        item
        for item in items
        if "llm" in item.capabilities
        and item.enabled
        and item.capability_models.get("llm")
    ]
    if not llm_items:
        raise ValueError(
            "No enabled OpenAI-compatible LLM provider with a selected model is configured"
        )

    try:
        slot_root.mkdir(parents=True, exist_ok=True)
    except (OSError, SQLAlchemyError) as exc:
        raise LLMSlotUnavailable("The LLM slot root is unavailable") from exc
    routes: list[ProviderRoute] = []
    slot_stores: list[LLMSlotStore] = []
    key_scope_hashes: list[str] = []
    for item in llm_items:
        secret = await provider_store.read_secret(owner_id, item.id)
        slot_dir = slot_root / str(item.id)
        try:
            if not slot_dir.exists() and initialize_missing_slots:
                slot_store = LLMSlotStore.initialize(slot_dir, subscription_id=item.id)
            else:
                slot_store = LLMSlotStore(slot_dir, subscription_id=item.id)
        except (OSError, SQLAlchemyError) as exc:
            raise LLMSlotUnavailable("The LLM slot could not be initialized") from exc
        slot_stores.append(slot_store)
        provider = get_adapter(item.adapter_type).create_llm(
            AdapterContext(
                ProviderConnectionConfig(
                    base_url=item.endpoint,
                    timeout_seconds=item.timeout_seconds,
                    connect_timeout_seconds=connect_timeout_seconds,
                    include_stream_usage=include_stream_usage
                    and item.capability.settings.supports_usage_reporting,
                    supports_streaming=item.capability.settings.supports_streaming,
                ),
                api_key_supplier=lambda s=secret: s,
                transport=transport,
                request_queue=request_queue_for_source(
                    item.id, item.queue.to_config(), revision=item.policy_version
                ),
            )
        )
        gateway = LLMGateway(
            provider,
            slot_store=slot_store,
            timeout_seconds=item.timeout_seconds,
            capture=capture_writer,
            provider_id=item.id,
            provider_key=item.provider_key,
        )
        key_scope_hash = compute_key_scope_hash(item.endpoint, secret)
        key_scope_hashes.append(key_scope_hash)
        routes.append(
            ProviderRoute(
                provider_id=item.id,
                provider_key=item.provider_key,
                model=item.capability_models["llm"],
                key_scope_hash=key_scope_hash,
                gateway=gateway,
                policy=_to_runtime_policy(item.usage_policy),
                enabled=True,
            )
        )

    async def read_usage(provider_id: UUID, policy: UsagePolicy) -> float:
        return await provider_store.windowed_usage(
            owner_id,
            provider_id,
            metric=policy.metric,
            window=policy.window,
        )

    async def record_usage(record: UsageRecord) -> None:
        await provider_store.record_usage(owner_id, record)

    router = PolicyLLMRouter(
        routes,
        allow_fallback=llm_items[0].allow_fallback,
        usage_reader=read_usage,
        usage_recorder=record_usage,
    )
    return LLMBundle(
        router=router,
        slot_stores=tuple(slot_stores),
        model=router.primary.model,
        signature=_bundle_signature(llm_items, key_scope_hashes),
    )


async def build_router_from_provider_store(
    provider_store: ProviderRepository,
    owner_id: UUID,
    *,
    slot_root: Path,
    transport: httpx2.AsyncBaseTransport | None = None,
    initialize_missing_slots: bool = False,
    connect_timeout_seconds: float = 10.0,
    include_stream_usage: bool = True,
    capture_writer: ContextCaptureWriter | None = None,
) -> PolicyLLMRouter:
    """Build a policy-checked router directly from persisted server-side provider records."""
    bundle = await build_llm_bundle_from_provider_store(
        provider_store,
        owner_id,
        slot_root=slot_root,
        transport=transport,
        initialize_missing_slots=initialize_missing_slots,
        connect_timeout_seconds=connect_timeout_seconds,
        include_stream_usage=include_stream_usage,
        capture_writer=capture_writer,
    )
    return bundle.router


async def build_worker_from_provider_store(
    chat_store: PostgresChat,
    provider_store: ProviderRepository,
    owner_id: UUID,
    *,
    slot_root: Path,
    transport: httpx2.AsyncBaseTransport | None = None,
    initialize_missing_slots: bool = False,
    emotion: EmotionEngine | None = None,
    memory: MemoryEngine | None = None,
    personality: PersonalityEngine | None = None,
    widget_engine: WidgetEngine | None = None,
    tool_service: ToolService | None = None,
    mcp_manager: MCPManager | None = None,
    vision: VisionProvider | None = None,
    vision_model: str = "",
    frame_context: FrameContextResolver | None = None,
    principal_mode: Literal["enforce", "disabled"] = "enforce",
    chat_logging: bool = False,
    content_policy: ContentCapturePolicy | None = None,
    capture_writer: ContextCaptureWriter | None = None,
    result_allowlists: Mapping[str, Collection[str] | None] | None = None,
) -> ChatWorker:
    router = await build_router_from_provider_store(
        provider_store,
        owner_id,
        slot_root=slot_root,
        transport=transport,
        initialize_missing_slots=initialize_missing_slots,
        capture_writer=capture_writer,
    )
    return ChatWorker(
        chat_store,
        MainAgent(router, router.primary.model),
        owner_id,
        emotion=emotion,
        memory=memory,
        personality=personality,
        widget_engine=widget_engine,
        tool_service=tool_service,
        mcp_manager=mcp_manager,
        vision=vision,
        vision_model=vision_model,
        frame_context=frame_context,
        principal_mode=principal_mode,
        chat_logging=chat_logging,
        content_policy=content_policy,
        result_allowlists=result_allowlists,
    )


class DynamicProviderChatWorker:
    """PostgreSQL-backed worker that resolves the owner's configured LLM provider per tick."""

    def __init__(
        self,
        chat_store: PostgresChat,
        provider_store: ProviderRepository,
        *,
        slot_root: Path,
        connect_timeout_seconds: float = 10.0,
        include_stream_usage: bool = True,
        transport: httpx2.AsyncBaseTransport | None = None,
        emotion: EmotionEngine | None = None,
        memory: MemoryEngine | None = None,
        personality: PersonalityEngine | None = None,
        widget_engine: WidgetEngine | None = None,
        tool_service: ToolService | None = None,
        mcp_manager: MCPManager | None = None,
        frame_context: FrameContextResolver | None = None,
        principal_mode: Literal["enforce", "disabled"] = "enforce",
        chat_logging: bool = False,
        content_policy: ContentCapturePolicy | None = None,
        capture_writer: ContextCaptureWriter | None = None,
        result_allowlists: Mapping[str, Collection[str] | None] | None = None,
    ) -> None:
        self._chat_store = chat_store
        self._provider_store = provider_store
        self._slot_root = slot_root
        self._connect_timeout_seconds = connect_timeout_seconds
        self._include_stream_usage = include_stream_usage
        self._transport = transport
        self._emotion = emotion
        self._memory = memory
        self._personality = personality
        self._widget_engine = widget_engine
        self._tool_service = tool_service
        self._mcp_manager = mcp_manager
        self._frame_context = frame_context
        self._principal_mode = principal_mode
        self._chat_logging = chat_logging
        self._content_policy = content_policy
        self._capture_writer = capture_writer
        self._result_allowlists = result_allowlists
        self._bundle_failures: dict[UUID, int] = {}

    async def tick_owner(self, owner_id: UUID) -> bool:
        try:
            router = await build_router_from_provider_store(
                self._provider_store,
                owner_id,
                slot_root=self._slot_root,
                transport=self._transport,
                initialize_missing_slots=True,
                connect_timeout_seconds=self._connect_timeout_seconds,
                include_stream_usage=self._include_stream_usage,
                capture_writer=self._capture_writer,
            )
        except ValueError:
            self._bundle_failures.pop(owner_id, None)
            # No LLM provider/model configured yet: keep heartbeat ready and fail any pending turn explicitly.
            worker_id = uuid4()
            async with self._chat_store.worker_lock() as acquired:
                if not acquired:
                    return False
                await self._chat_store.record_worker_heartbeat(worker_id, "ready")
                claim = await self._chat_store.claim(owner_id, worker_id)
                if claim is None:
                    return False
                await self._chat_store.finish(
                    claim, "chat.failed", code="provider_unconfigured"
                )
                logging.getLogger(__name__).warning(
                    "chat_failed code=provider_unconfigured trace_id=%s job_id=%s",
                    claim.turn.trace_id,
                    claim.turn.id,
                )
                return True
        except (
            LLMSlotUnavailable,
            LLMEndpointBlocked,
            ProviderUnavailable,
            OSError,
            SQLAlchemyError,
        ) as exc:
            failures, persistent = _next_bundle_failure(
                self._bundle_failures, owner_id, exc
            )
            logging.getLogger(__name__).warning(
                "chat_worker_bundle_unavailable reason=%s error_type=%s failures=%s persistent=%s",
                _bundle_failure_reason(exc),
                type(exc).__name__,
                failures,
                "true" if persistent else "false",
            )
            if persistent:
                return await _fail_pending_turns(
                    self._chat_store,
                    owner_id,
                    code=_bundle_failure_code(exc),
                )
            await _record_worker_blocked(self._chat_store)
            return False
        except Exception as exc:  # noqa: BLE001 - worker tick stays alive.
            self._bundle_failures.pop(owner_id, None)
            exception_class, reason = classify_exception(exc)
            logging.getLogger(__name__).error(
                "chat_worker_bundle_failed exception_class=%s reason=%s traceback=%s",
                exception_class,
                reason,
                sanitize_traceback_text("".join(traceback.format_exception(exc))),
            )
            return False
        self._bundle_failures.pop(owner_id, None)
        vision = await build_vision_from_provider_store(
            self._provider_store,
            owner_id,
            transport=self._transport,
            connect_timeout_seconds=self._connect_timeout_seconds,
        )
        worker = ChatWorker(
            self._chat_store,
            MainAgent(router, router.primary.model),
            owner_id,
            emotion=self._emotion,
            memory=self._memory,
            personality=self._personality,
            widget_engine=self._widget_engine,
            tool_service=self._tool_service,
            mcp_manager=self._mcp_manager,
            vision=vision[0] if vision is not None else None,
            vision_model=vision[1] if vision is not None else "",
            frame_context=self._frame_context,
            principal_mode=self._principal_mode,
            chat_logging=self._chat_logging,
            content_policy=self._content_policy,
            result_allowlists=self._result_allowlists,
        )
        return await worker.tick()


class DynamicAgentWorker:
    """Resolve one shared LLM bundle per tick and run chat plus specialist jobs."""

    def __init__(
        self,
        chat_store: PostgresChat,
        provider_store: ProviderRepository,
        *,
        slot_root: Path,
        connect_timeout_seconds: float = 10.0,
        include_stream_usage: bool = True,
        transport: httpx2.AsyncBaseTransport | None = None,
        emotion: EmotionEngine | None = None,
        memory: MemoryEngine | None = None,
        personality: PersonalityEngine | None = None,
        widget_engine: WidgetEngine | None = None,
        tool_service: ToolService | None = None,
        mcp_manager: MCPManager | None = None,
        frame_context: FrameContextResolver | None = None,
        principal_mode: Literal["enforce", "disabled"] = "enforce",
        chat_logging: bool = False,
        content_policy: ContentCapturePolicy | None = None,
        capture_writer: ContextCaptureWriter | None = None,
        scheduler: PriorityJobScheduler | None = None,
        bundle_builder: Callable[..., Awaitable[LLMBundle]] | None = None,
        specialist_factory: Callable[[LLMBundle], SpecialistExecutor] | None = None,
        agent_runs: AgentRunRecorder | None = None,
        specialist_worker_id: str | None = None,
        proactive_runtime: ProactiveRuntime | None = None,
        tool_classes: ToolClassSource | None = None,
        result_allowlists: ResultAllowlistSource | None = None,
    ) -> None:
        self._chat_store = chat_store
        self._provider_store = provider_store
        self._slot_root = slot_root
        self._connect_timeout_seconds = connect_timeout_seconds
        self._include_stream_usage = include_stream_usage
        self._transport = transport
        self._emotion = emotion
        self._memory = memory
        self._personality = personality
        self._widget_engine = widget_engine
        self._tool_service = tool_service
        self._mcp_manager = mcp_manager
        self._frame_context = frame_context
        self._principal_mode = principal_mode
        self._chat_logging = chat_logging
        self._content_policy = content_policy
        self._capture_writer = capture_writer
        self._scheduler = scheduler
        self._bundle_builder = bundle_builder
        self._specialist_factory = specialist_factory
        self._agent_runs = agent_runs
        self._specialist_worker_id = specialist_worker_id or f"specialist-{uuid4()}"
        self._proactive_runtime = proactive_runtime
        self._tool_classes = tool_classes
        self._result_allowlists = result_allowlists
        self._bundle: LLMBundle | None = None
        self._bundle_failures: dict[UUID, int] = {}
        self._stopped = False
        if proactive_runtime is not None and scheduler is not None:
            proactive_runtime.set_scheduler(scheduler)
        _emit_worker_lifecycle("worker.started")

    @property
    def bundle(self) -> LLMBundle | None:
        return self._bundle

    def set_scheduler(self, scheduler: PriorityJobScheduler | None) -> None:
        self._scheduler = scheduler
        if self._proactive_runtime is not None:
            self._proactive_runtime.set_scheduler(scheduler)

    async def aclose(self) -> None:
        try:
            if self._bundle is not None:
                await self._bundle.aclose()
                self._bundle = None
        finally:
            if not self._stopped:
                self._stopped = True
                _emit_worker_lifecycle("worker.stopped")

    async def _resolve_bundle(self, owner_id: UUID) -> LLMBundle:
        builder = self._bundle_builder or build_llm_bundle_from_provider_store
        bundle = await builder(
            self._provider_store,
            owner_id,
            slot_root=self._slot_root,
            transport=self._transport,
            initialize_missing_slots=True,
            connect_timeout_seconds=self._connect_timeout_seconds,
            include_stream_usage=self._include_stream_usage,
            capture_writer=self._capture_writer,
        )
        if self._bundle is not None and self._bundle.signature == bundle.signature:
            await bundle.aclose()
            return self._bundle
        if self._bundle is not None:
            await self._bundle.aclose()
        self._bundle = bundle
        return bundle

    async def _fail_unconfigured(self, owner_id: UUID) -> bool:
        worker_id = uuid4()
        async with self._chat_store.worker_lock() as acquired:
            if not acquired:
                return False
            await self._chat_store.record_worker_heartbeat(worker_id, "ready")
            claim = await self._chat_store.claim(owner_id, worker_id)
            if claim is None:
                return False
            await self._chat_store.finish(
                claim, "chat.failed", code="provider_unconfigured"
            )
            logging.getLogger(__name__).warning(
                "chat_failed code=provider_unconfigured trace_id=%s job_id=%s",
                claim.turn.trace_id,
                claim.turn.id,
            )
            return True

    async def _schedule_proactive_rules(self, owner_id: UUID) -> None:
        runtime = self._proactive_runtime
        if runtime is None or self._scheduler is None:
            return
        try:
            await runtime.schedule_rules(owner_id)
        except Exception as exc:  # noqa: BLE001 - proactive scheduling is best effort.
            exception_class, reason = classify_exception(exc)
            logging.getLogger(__name__).error(
                "proactive_rule_schedule_failed exception_class=%s reason=%s "
                "traceback=%s",
                exception_class,
                reason,
                sanitize_traceback_text("".join(traceback.format_exception(exc))),
            )

    async def _tick_proactive_deliveries(self, owner_id: UUID) -> bool:
        runtime = self._proactive_runtime
        if runtime is None:
            return False
        try:
            return await runtime.tick_deliveries(owner_id)
        except Exception as exc:  # noqa: BLE001 - proactive tick stays alive.
            exception_class, reason = classify_exception(exc)
            logging.getLogger(__name__).error(
                "proactive_delivery_tick_failed exception_class=%s reason=%s "
                "traceback=%s",
                exception_class,
                reason,
                sanitize_traceback_text("".join(traceback.format_exception(exc))),
            )
            return False

    @staticmethod
    def _specialist_registered(registered: RegisteredTool) -> RegisteredTool:
        """Allow manifest-scoped specialist roles to use owner-scoped tools."""
        if "owner" not in registered.definition.roles:
            return registered
        roles = registered.definition.roles | {role.value for role in SPECIALIST_ROLES}
        return replace(
            registered,
            definition=registered.definition.model_copy(update={"roles": roles}),
        )

    async def _owner_tool_service(self, owner_id: UUID) -> ToolService | None:
        """Build a specialist tool service with base and owner MCP tools."""
        if self._tool_service is None:
            return None
        tools_by_id = dict(self._tool_service.registry.tools)
        if self._mcp_manager is not None:
            try:
                for registered in await build_owner_tools(self._mcp_manager, owner_id):
                    tools_by_id.setdefault(
                        registered.definition.tool_id,
                        self._specialist_registered(registered),
                    )
            except Exception as exc:  # noqa: BLE001 - catalog outage fails closed to base tools.
                exception_class, reason = classify_exception(exc)
                logging.getLogger(__name__).warning(
                    "agent_worker_tool_catalog_failed exception_class=%s reason=%s",
                    exception_class,
                    reason,
                )
        return ToolService(
            self._tool_service.repository,
            ToolRegistry(list(tools_by_id.values())),
            ttl=self._tool_service.ttl,
            timeout=self._tool_service.timeout,
            policy=self._tool_service.policy,
            mail_send=self._tool_service.mail_send,
            permission_filter=self._tool_service.permission_filter,
        )

    def _concrete_tool_policy(
        self, service: ToolService | None
    ) -> tuple[dict[str, str], dict[str, frozenset[str] | None] | None]:
        """Resolve server policy sources into concrete maps for SpecialistWorker."""
        if service is None:
            return {}, None
        tool_classes: dict[str, str] = {}
        result_allowlists: dict[str, frozenset[str] | None] = {}
        for tool_id, registered in service.registry.tools.items():
            definition = registered.definition
            tool_class = resolve_tool_class(definition, self._tool_classes)
            if tool_class is not None:
                tool_classes[tool_id] = tool_class
            allowed = resolve_result_allowlist(
                definition,
                tool_class=tool_class,
                alias=role_tool_alias(tool_id),
                result_allowlists=self._result_allowlists,
            )
            if self._result_allowlists is not None:
                result_allowlists[tool_id] = allowed
        return (
            tool_classes,
            result_allowlists if self._result_allowlists is not None else None,
        )

    async def _run_proactive_without_llm(self, owner_id: UUID) -> bool:
        runtime = self._proactive_runtime
        scheduler = self._scheduler
        if runtime is None or scheduler is None:
            return False
        tool_classes, result_allowlists = self._concrete_tool_policy(self._tool_service)
        worker = SpecialistWorker(
            scheduler,
            owner_id,
            ProactiveSpecialistExecutor(None, runtime),
            worker_id=self._specialist_worker_id,
            runs=self._agent_runs,
            clock=scheduler.clock,
            kinds={AgentRole.PROACTIVE.value},
            tool_service=self._tool_service,
            principal_mode=self._principal_mode,
            tool_classes=tool_classes,
            result_allowlists=result_allowlists,
        )
        processed = await worker.tick()
        return processed

    async def tick_owner(self, owner_id: UUID) -> bool:
        await self._schedule_proactive_rules(owner_id)
        try:
            bundle = await self._resolve_bundle(owner_id)
        except ValueError:
            self._bundle_failures.pop(owner_id, None)
            processed = await self._run_proactive_without_llm(owner_id)
            failed = await self._fail_unconfigured(owner_id)
            delivered = await self._tick_proactive_deliveries(owner_id)
            return processed or failed or delivered
        except (
            LLMSlotUnavailable,
            LLMEndpointBlocked,
            ProviderUnavailable,
            OSError,
            SQLAlchemyError,
        ) as exc:
            failures, persistent = _next_bundle_failure(
                self._bundle_failures, owner_id, exc
            )
            logging.getLogger(__name__).warning(
                "agent_worker_bundle_unavailable reason=%s error_type=%s failures=%s persistent=%s",
                _bundle_failure_reason(exc),
                type(exc).__name__,
                failures,
                "true" if persistent else "false",
            )
            if persistent:
                failed = await _fail_pending_turns(
                    self._chat_store,
                    owner_id,
                    code=_bundle_failure_code(exc),
                )
            else:
                await _record_worker_blocked(self._chat_store)
                failed = False
            processed = await self._run_proactive_without_llm(owner_id)
            delivered = await self._tick_proactive_deliveries(owner_id)
            return processed or failed or delivered
        except Exception as exc:  # noqa: BLE001 - worker tick stays alive.
            self._bundle_failures.pop(owner_id, None)
            exception_class, reason = classify_exception(exc)
            logging.getLogger(__name__).error(
                "agent_worker_bundle_failed exception_class=%s reason=%s "
                "traceback=%s",
                exception_class,
                reason,
                sanitize_traceback_text("".join(traceback.format_exception(exc))),
            )
            processed = await self._run_proactive_without_llm(owner_id)
            delivered = await self._tick_proactive_deliveries(owner_id)
            return processed or delivered
        self._bundle_failures.pop(owner_id, None)

        if self._scheduler is not None:
            try:
                await run_sync(
                    SlotReconciler(self._scheduler, bundle.slot_stores).reconcile
                )
            except Exception as exc:  # noqa: BLE001 - reconcile failure stays non-fatal.
                exception_class, reason = classify_exception(exc)
                logging.getLogger(__name__).error(
                    "slot_reconcile_failed exception_class=%s reason=%s traceback=%s",
                    exception_class,
                    reason,
                    sanitize_traceback_text("".join(traceback.format_exception(exc))),
                )

        vision = await build_vision_from_provider_store(
            self._provider_store,
            owner_id,
            transport=self._transport,
            connect_timeout_seconds=self._connect_timeout_seconds,
        )
        chat_worker = ChatWorker(
            self._chat_store,
            MainAgent(bundle.router, bundle.model),
            owner_id,
            emotion=self._emotion,
            memory=self._memory,
            personality=self._personality,
            widget_engine=self._widget_engine,
            tool_service=self._tool_service,
            mcp_manager=self._mcp_manager,
            vision=vision[0] if vision is not None else None,
            vision_model=vision[1] if vision is not None else "",
            frame_context=self._frame_context,
            principal_mode=self._principal_mode,
            chat_logging=self._chat_logging,
            content_policy=self._content_policy,
            result_allowlists=self._result_allowlists,
            tool_classes=self._tool_classes,
        )
        specialist_worker: SpecialistWorker | None = None
        if self._scheduler is not None:
            scheduler = self._scheduler
            specialist_service = await self._owner_tool_service(owner_id)
            specialist_classes, specialist_allowlists = self._concrete_tool_policy(
                specialist_service
            )
            executor: SpecialistExecutor = (
                self._specialist_factory(bundle)
                if self._specialist_factory is not None
                else RoleExecutor(bundle.router, bundle.model)
            )
            if self._proactive_runtime is not None:
                executor = ProactiveSpecialistExecutor(
                    executor, self._proactive_runtime
                )
            holder: list[SpecialistWorker | None] = [None]

            async def should_yield() -> bool:
                worker = holder[0]
                if worker is None:
                    return False
                current = worker.active_priority
                if current is None:
                    return False
                pending = await run_sync(worker.next_priority)
                if pending is not None and pending.rank < current.rank:
                    return True
                if current.rank >= Priority.P2.rank:
                    counts = await self._chat_store.job_counts(owner_id)
                    if counts.get("queued", 0) > 0:
                        return True
                return False

            specialist_worker = SpecialistWorker(
                scheduler,
                owner_id,
                executor,
                worker_id=self._specialist_worker_id,
                runs=self._agent_runs,
                clock=scheduler.clock,
                should_yield=should_yield,
                kinds=(
                    SPECIALIST_ROLES if self._proactive_runtime is not None else None
                ),
                slot_stores=bundle.slot_stores,
                tool_service=specialist_service,
                principal_mode=self._principal_mode,
                tool_classes=specialist_classes,
                result_allowlists=specialist_allowlists,
            )
            holder[0] = specialist_worker

        processed = False
        if specialist_worker is not None:
            while True:
                priority = await run_sync(specialist_worker.next_priority)
                if priority != Priority.P0:
                    break
                if not await specialist_worker.tick():
                    break
                processed = True

        if await chat_worker.tick():
            await self._tick_proactive_deliveries(owner_id)
            return True

        if specialist_worker is not None:
            pending_priority = await run_sync(specialist_worker.next_priority)
            if pending_priority is None or pending_priority.rank > Priority.P1.rank:
                # A pending chat turn that the chat worker could not claim
                # (lock contention or blocked slot) must not let P2+ specialist
                # jobs claim and immediately yield in a spin loop.
                counts = await self._chat_store.job_counts(owner_id)
                if counts.get("queued", 0) > 0:
                    await self._tick_proactive_deliveries(owner_id)
                    return processed
            if await specialist_worker.tick():
                processed = True
        await self._tick_proactive_deliveries(owner_id)
        return processed
