"""Policy-checked LLM routing, quota enforcement, and usage tracking (FR-14/23, ADR-003)."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import math
import random
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AbstractContextManager, aclosing, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import SlotState
from pda_logging.context import get_trace, retry_span
from pda_providers.llm import (
    CancelResult,
    LLMAuthenticationError,
    LLMCompleted,
    LLMEndpointBlocked,
    LLMEvent,
    LLMProviderError,
    LLMRateLimited,
    LLMRequest,
    LLMRequestCancelled,
    LLMTextDelta,
    LLMTimeout,
    LLMToolCallDelta,
    UnsupportedLLMModel,
    classify_llm_error,
)

type LimitMode = Literal["unlimited", "soft", "hard"]
type UsageMetric = Literal["requests", "tokens", "cost"]
type UsageWindow = Literal["day", "month"]
type Sleeper = Callable[[float], Awaitable[object]]

# Rate-limited requests are rejected before provider execution, so the single
# LLM slot is released and a short bounded retry is safe (ADR-003).
RATE_LIMIT_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0)
RATE_LIMIT_RETRY_MAX_DELAY = 10.0
type UsageOutcome = Literal[
    "succeeded",
    "rate_limited",
    "timeout",
    "unsupported_model",
    "auth_failed",
    "endpoint_blocked",
    "quota_blocked",
    "cancelled",
    "failed",
]


class LLMQuotaExceeded(LLMProviderError):
    """The configured hard usage limit blocked provider execution."""


def compute_key_scope_hash(base_url: str, api_key: str | None) -> str:
    """Compute a non-reversible fingerprint to prevent same-key concurrency bypass."""
    normalized_url = base_url.strip().rstrip("/").lower()
    material = f"{normalized_url}\x00{(api_key or '').strip()}".encode()
    return hashlib.sha256(material).hexdigest()


@dataclass(frozen=True, slots=True)
class UsagePolicy:
    mode: LimitMode = "unlimited"
    metric: UsageMetric = "requests"
    window: UsageWindow = "day"
    threshold: float | None = None
    cost_per_1k_input_tokens: float | None = None
    cost_per_1k_output_tokens: float | None = None
    currency: str = "USD"

    def __post_init__(self) -> None:
        if self.mode == "unlimited":
            if self.threshold is not None:
                raise ValueError("Unlimited usage policy must have threshold=None")
        else:
            if self.threshold is None or self.threshold < 0:
                raise ValueError("Soft or hard usage policy requires threshold >= 0")


@dataclass(frozen=True, slots=True)
class UsageRecord:
    provider_id: UUID
    provider_key: str
    request_id: UUID
    model: str
    outcome: UsageOutcome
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


@dataclass(frozen=True, slots=True)
class ProviderRoute:
    provider_id: UUID
    provider_key: str
    model: str
    key_scope_hash: str
    gateway: LLMGateway
    policy: UsagePolicy
    enabled: bool = True

    def __post_init__(self) -> None:
        if not self.provider_key.strip():
            raise ValueError("provider_key is required")
        if not self.model.strip():
            raise ValueError("model is required")
        if not self.key_scope_hash.strip():
            raise ValueError("key_scope_hash is required")


type UsageReader = Callable[[UUID, UsagePolicy], float | Awaitable[float]]
type UsageRecorder = Callable[[UsageRecord], None | Awaitable[object]]


def _estimate_tokens(text: str) -> int:
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, (len(stripped) + 3) // 4)


def _estimate_cost(
    policy: UsagePolicy, prompt_tokens: int, completion_tokens: int
) -> float | None:
    if (
        policy.cost_per_1k_input_tokens is None
        and policy.cost_per_1k_output_tokens is None
    ):
        return None
    in_cost = (prompt_tokens / 1000.0) * (policy.cost_per_1k_input_tokens or 0.0)
    out_cost = (completion_tokens / 1000.0) * (policy.cost_per_1k_output_tokens or 0.0)
    return round(in_cost + out_cost, 6)


def _classify_route_error(exc: Exception) -> tuple[UsageOutcome, str]:
    if isinstance(exc, LLMQuotaExceeded):
        return "quota_blocked", "quota_exceeded"
    return classify_llm_error(exc)


def _retry_span_scope(retry_index: int) -> AbstractContextManager[Any]:
    """Open a retry span for retried attempts when a trace is active."""

    if retry_index < 1 or get_trace() is None:
        return nullcontext()
    return retry_span(retry_index)


def _make_usage_record(
    route: ProviderRoute,
    request_id: UUID,
    model: str,
    *,
    outcome: UsageOutcome,
    error_code: str | None,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    measured: bool,
    started_monotonic: float,
    ttft_ms: int | None,
    soft_limit_warning: bool,
) -> UsageRecord:
    return UsageRecord(
        provider_id=route.provider_id,
        provider_key=route.provider_key,
        request_id=request_id,
        model=model,
        outcome=outcome,
        error_code=error_code,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        measured=measured,
        latency_ms=int((time.monotonic() - started_monotonic) * 1000),
        ttft_ms=ttft_ms,
        estimated_cost=_estimate_cost(route.policy, prompt_tokens, completion_tokens),
        currency=route.policy.currency,
        soft_limit_warning=soft_limit_warning,
        occurred_at=datetime.now(UTC),
    )


class PolicyLLMRouter:
    """Enforce personal single-key exclusivity, quotas, and authorized fallback."""

    def __init__(
        self,
        routes: Sequence[ProviderRoute],
        *,
        allow_fallback: bool = False,
        usage_reader: UsageReader | None = None,
        usage_recorder: UsageRecorder | None = None,
        rate_limit_retry_delays: Sequence[float] = RATE_LIMIT_RETRY_DELAYS,
        sleep: Sleeper | None = None,
    ) -> None:
        delays = tuple(rate_limit_retry_delays)
        if any(not math.isfinite(delay) or delay < 0 for delay in delays):
            raise ValueError("Rate limit retry delays must be finite and non-negative")
        self._rate_limit_retry_delays = delays
        self._sleep: Sleeper = sleep or asyncio.sleep
        enabled_routes = [route for route in routes if route.enabled]
        if not enabled_routes:
            raise ValueError("At least one enabled LLM provider route is required")
        seen_scopes: set[str] = set()
        for route in routes:
            if route.key_scope_hash in seen_scopes:
                raise ValueError(
                    "Refusing duplicate key scope across routes to prevent concurrency bypass"
                )
            seen_scopes.add(route.key_scope_hash)
            if (
                route.enabled
                and route.policy.mode != "unlimited"
                and usage_reader is None
            ):
                raise ValueError(
                    "A usage_reader is required when soft or hard usage limits are configured"
                )
        self._routes = tuple(enabled_routes)
        self._allow_fallback = allow_fallback
        self._usage_reader = usage_reader
        self._usage_recorder = usage_recorder
        self._active_route: ProviderRoute | None = None

    @property
    def primary(self) -> ProviderRoute:
        return self._routes[0]

    @property
    def active_request_id(self) -> UUID | None:
        for route in self._routes:
            active = route.gateway.active_request_id
            if active is not None:
                return active
        return None

    def slot_state(self) -> SlotState:
        for route in self._routes:
            if route.gateway.active_request_id is not None:
                return route.gateway.slot_state()
        return self.primary.gateway.slot_state()

    async def _record(self, record: UsageRecord) -> None:
        if self._usage_recorder is None:
            return
        result = self._usage_recorder(record)
        if inspect.isawaitable(result):
            await result

    async def _record_attempt(
        self,
        route: ProviderRoute,
        request_id: UUID,
        model: str,
        *,
        outcome: UsageOutcome,
        error_code: str | None,
        started: float,
        ttft_ms: int | None,
        soft_limit_warning: bool,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        measured: bool = True,
    ) -> None:
        await self._record(
            _make_usage_record(
                route,
                request_id,
                model,
                outcome=outcome,
                error_code=error_code,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                measured=measured,
                started_monotonic=started,
                ttft_ms=ttft_ms,
                soft_limit_warning=soft_limit_warning,
            )
        )

    def _rate_limit_retry_delay(
        self, exc: LLMRateLimited, retry_index: int
    ) -> float | None:
        if exc.retry_after is not None:
            return (
                exc.retry_after
                if exc.retry_after <= RATE_LIMIT_RETRY_MAX_DELAY
                else None
            )
        delay = self._rate_limit_retry_delays[retry_index]
        if delay <= 0:
            return 0.0
        return delay + random.uniform(0.0, delay * 0.2)

    async def _check_policy(self, route: ProviderRoute) -> bool:
        """Return True if soft-limit warning applies; raise LLMQuotaExceeded on hard block."""
        policy = route.policy
        if policy.mode == "unlimited" or policy.threshold is None:
            return False
        if self._usage_reader is None:
            raise LLMQuotaExceeded("Usage tracking is unavailable for enforced quota")
        raw_used = self._usage_reader(route.provider_id, policy)
        used = float(await raw_used if inspect.isawaitable(raw_used) else raw_used)
        if used >= policy.threshold:
            if policy.mode == "hard":
                raise LLMQuotaExceeded(
                    f"Hard usage limit reached for provider {route.provider_key}"
                )
            return True
        return False

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        candidates = self._routes if self._allow_fallback else (self._routes[0],)
        last_error: Exception | None = None
        prompt_est = sum(_estimate_tokens(m.text) for m in request.messages)

        for index, route in enumerate(candidates):
            routed_request = (
                request
                if index == 0 and request.model == route.model
                else LLMRequest(
                    request.request_id,
                    route.model,
                    request.messages,
                    tools=request.tools,
                    tool_choice=request.tool_choice,
                    parallel_tool_calls=request.parallel_tool_calls,
                    capture=request.capture,
                )
            )
            soft_warning = False
            try:
                soft_warning = await self._check_policy(route)
            except LLMQuotaExceeded as exc:
                await self._record_attempt(
                    route,
                    request.request_id,
                    routed_request.model,
                    outcome="quota_blocked",
                    error_code="quota_exceeded",
                    started=time.monotonic(),
                    ttft_ms=None,
                    soft_limit_warning=False,
                )
                last_error = exc
                if index + 1 < len(candidates):
                    continue
                raise

            retry_index = 0
            while True:
                started = time.monotonic()
                ttft_ms: int | None = None
                received_chunks: list[str] = []
                self._active_route = route
                try:
                    with _retry_span_scope(retry_index):
                        async with aclosing(
                            route.gateway.stream(routed_request)
                        ) as upstream:
                            async for event in upstream:
                                if isinstance(event, LLMTextDelta):
                                    if ttft_ms is None:
                                        ttft_ms = int(
                                            (time.monotonic() - started) * 1000
                                        )
                                    received_chunks.append(event.text)
                                    yield event
                                elif isinstance(event, LLMToolCallDelta):
                                    if ttft_ms is None:
                                        ttft_ms = int(
                                            (time.monotonic() - started) * 1000
                                        )
                                    received_chunks.append(event.arguments)
                                    yield event
                                elif isinstance(event, LLMCompleted):
                                    usage = event.usage
                                    if usage is not None and (
                                        usage.prompt_tokens is not None
                                        or usage.completion_tokens is not None
                                        or usage.total_tokens is not None
                                    ):
                                        p_tok = usage.prompt_tokens or 0
                                        c_tok = usage.completion_tokens or 0
                                        t_tok = (
                                            usage.total_tokens
                                            if usage.total_tokens is not None
                                            else p_tok + c_tok
                                        )
                                        measured = usage.measured
                                    else:
                                        p_tok = prompt_est
                                        c_tok = _estimate_tokens(
                                            "".join(received_chunks)
                                        )
                                        t_tok = p_tok + c_tok
                                        measured = False
                                    await self._record_attempt(
                                        route,
                                        request.request_id,
                                        routed_request.model,
                                        outcome="succeeded",
                                        error_code=None,
                                        started=started,
                                        ttft_ms=ttft_ms,
                                        soft_limit_warning=soft_warning,
                                        prompt_tokens=p_tok,
                                        completion_tokens=c_tok,
                                        total_tokens=t_tok,
                                        measured=measured,
                                    )
                                    yield event
                                    return
                except LLMGatewayBusy:
                    # Never bypass an active or unknown-status slot by switching providers.
                    raise
                except LLMRateLimited as exc:
                    outcome, err_code = _classify_route_error(exc)
                    await self._record_attempt(
                        route,
                        request.request_id,
                        routed_request.model,
                        outcome=outcome,
                        error_code=err_code,
                        started=started,
                        ttft_ms=ttft_ms,
                        soft_limit_warning=soft_warning,
                    )
                    last_error = exc
                    if received_chunks:
                        raise
                    if retry_index < len(self._rate_limit_retry_delays):
                        delay = self._rate_limit_retry_delay(exc, retry_index)
                        if delay is not None:
                            retry_index += 1
                            if delay > 0:
                                await self._sleep(delay)
                            continue
                    if index + 1 < len(candidates):
                        break
                    raise
                except (
                    UnsupportedLLMModel,
                    LLMAuthenticationError,
                    LLMEndpointBlocked,
                ) as exc:
                    outcome, err_code = _classify_route_error(exc)
                    await self._record_attempt(
                        route,
                        request.request_id,
                        routed_request.model,
                        outcome=outcome,
                        error_code=err_code,
                        started=started,
                        ttft_ms=ttft_ms,
                        soft_limit_warning=soft_warning,
                    )
                    last_error = exc
                    if not received_chunks and index + 1 < len(candidates):
                        break
                    raise
                except (LLMTimeout, LLMRequestCancelled, LLMProviderError) as exc:
                    outcome, err_code = _classify_route_error(exc)
                    c_est = _estimate_tokens("".join(received_chunks))
                    p_used = prompt_est if received_chunks else 0
                    await self._record_attempt(
                        route,
                        request.request_id,
                        routed_request.model,
                        outcome=outcome,
                        error_code=err_code,
                        started=started,
                        ttft_ms=ttft_ms,
                        soft_limit_warning=soft_warning,
                        prompt_tokens=p_used,
                        completion_tokens=c_est,
                        total_tokens=(p_used + c_est) if received_chunks else 0,
                        measured=False,
                    )
                    raise
                finally:
                    self._active_route = None

        if last_error is not None:
            raise last_error

    async def cancel_active(self, request_id: UUID) -> CancelResult:
        if self._active_route is None:
            return CancelResult.UNCONFIRMED
        return await self._active_route.gateway.cancel_active(request_id)

    async def confirm_termination(self, request_id: UUID) -> CancelResult:
        for route in self._routes:
            if route.gateway.active_request_id == request_id:
                return await route.gateway.confirm_termination(request_id)
        return CancelResult.UNCONFIRMED
