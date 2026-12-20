"""Server-side worker wiring for OpenAI-compatible providers and durable slots."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from uuid import UUID

import httpx2
from pydantic import BaseModel, ConfigDict, PositiveFloat, model_validator

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_agent_runtime.provider_router import (
    LimitMode,
    PolicyLLMRouter,
    ProviderRoute,
    UsageMetric,
    UsagePolicy,
    UsageReader,
    UsageRecorder,
    UsageWindow,
    compute_key_scope_hash,
)
from pda_persistence.postgres import PostgresChat
from pda_providers.openai_compatible import (
    OpenAICompatibleConfig,
    OpenAICompatibleLLMProvider,
)
from pda_worker.chat import ChatWorker


class ProviderRuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    provider_id: UUID
    provider_key: str
    base_url: str
    model: str
    api_key_ref: Path | None = None
    slot_directory: Path
    timeout_seconds: PositiveFloat = 60.0
    connect_timeout_seconds: PositiveFloat = 10.0
    max_concurrent_requests: Literal[1] = 1
    include_stream_usage: bool = True
    limit_mode: LimitMode = "unlimited"
    limit_metric: UsageMetric = "requests"
    limit_window: UsageWindow = "day"
    limit_threshold: float | None = None
    cost_per_1k_input_tokens: float | None = None
    cost_per_1k_output_tokens: float | None = None
    currency: str = "USD"
    enabled: bool = True

    @model_validator(mode="after")
    def _validate_fields(self) -> ProviderRuntimeConfig:
        if not self.provider_key.strip():
            raise ValueError("provider_key is required")
        if not self.model.strip():
            raise ValueError("model is required")
        UsagePolicy(
            mode=self.limit_mode,
            metric=self.limit_metric,
            window=self.limit_window,
            threshold=self.limit_threshold,
            cost_per_1k_input_tokens=self.cost_per_1k_input_tokens,
            cost_per_1k_output_tokens=self.cost_per_1k_output_tokens,
            currency=self.currency,
        )
        return self


class WorkerLLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    primary: ProviderRuntimeConfig
    fallback: tuple[ProviderRuntimeConfig, ...] = ()
    allow_fallback: bool = False
    allowed_local_hosts: tuple[str, ...] = ()


def _read_secret(path: Path | None) -> str | None:
    if path is None:
        return None
    text = path.read_text(encoding="utf-8").strip()
    return text or None


def build_worker_router(
    config: WorkerLLMConfig,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    usage_reader: UsageReader | None = None,
    usage_recorder: UsageRecorder | None = None,
) -> PolicyLLMRouter:
    allowed_hosts = frozenset(config.allowed_local_hosts)
    routes: list[ProviderRoute] = []
    for item in (config.primary, *config.fallback):
        secret_path = item.api_key_ref
        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(
                base_url=item.base_url,
                timeout_seconds=item.timeout_seconds,
                connect_timeout_seconds=item.connect_timeout_seconds,
                allowed_local_hosts=allowed_hosts,
                include_stream_usage=item.include_stream_usage,
            ),
            api_key_supplier=lambda p=secret_path: _read_secret(p),
            transport=transport,
        )
        slot_store = LLMSlotStore(item.slot_directory, subscription_id=item.provider_id)
        gateway = LLMGateway(
            provider,
            slot_store=slot_store,
            timeout_seconds=item.timeout_seconds,
        )
        policy = UsagePolicy(
            mode=item.limit_mode,
            metric=item.limit_metric,
            window=item.limit_window,
            threshold=item.limit_threshold,
            cost_per_1k_input_tokens=item.cost_per_1k_input_tokens,
            cost_per_1k_output_tokens=item.cost_per_1k_output_tokens,
            currency=item.currency,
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
                policy=policy,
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
) -> ChatWorker:
    router = build_worker_router(
        config,
        transport=transport,
        usage_reader=usage_reader,
        usage_recorder=usage_recorder,
    )
    return ChatWorker(store, MainAgent(router, config.primary.model), owner_id)
