"""Policy-checked LLM routing, quota enforcement, and usage tracking (FR-14/23, ADR-003)."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import math
import random
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AbstractContextManager, aclosing, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import SlotState
from pda_logging import LogLevel, get_logger
from pda_logging.context import get_trace, retry_span
from pda_logging.metrics import counter as _metric_counter
from pda_logging.metrics import summary as _metric_summary
from pda_logging.redaction import SAFE_ERROR_CODES, classify_exception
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
    LLMUsage,
    UnsupportedLLMModel,
    classify_llm_error,
)

type LimitMode = Literal["unlimited", "soft", "hard"]
type UsageMetric = Literal["requests", "tokens", "cost", "audio_seconds"]
type UsageUnit = Literal["tokens", "audio_seconds"]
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


_PROVIDER_LOGGER = get_logger("provider")

# Low-cardinality Prometheus families (#41). Labels are bounded identifiers:
# provider_key (one per registered provider), terminal outcome, safe reason
# code, and token kind. Request/turn IDs and user text are never labels.
_LLM_REQUESTS_TOTAL = _metric_counter(
    "pda_llm_requests_total",
    "LLM provider attempts by provider, outcome and reason code.",
)
_LLM_TTFT_SECONDS = _metric_summary(
    "pda_llm_ttft_seconds",
    "LLM time to first token in seconds by provider.",
)
_LLM_DURATION_SECONDS = _metric_summary(
    "pda_llm_duration_seconds",
    "LLM request attempt duration in seconds by provider.",
)
_LLM_OUTPUT_TPS = _metric_summary(
    "pda_llm_output_tokens_per_second",
    "LLM output token generation speed in tokens per second by provider.",
)
# Named ``..._by_kind_total`` on purpose: the Preflight/Reasoning Effort
# ticket (#416) owns ``pda_llm_tokens_total`` with request_kind labels.
_LLM_TOKENS_TOTAL = _metric_counter(
    "pda_llm_tokens_by_kind_total",
    "LLM tokens by provider and kind (input, output, reasoning).",
)

LLM_REQUEST_STARTED = "llm.request.started"
LLM_REQUEST_FIRST_TOKEN = "llm.request.first_token"
LLM_REQUEST_FINISHED = "llm.request.finished"
LLM_REQUEST_FAILED = "llm.request.failed"
LLM_REQUEST_CANCELLED = "llm.request.cancelled"

_REQUEST_KINDS = frozenset({"preflight", "chat", "specialist", "other"})
_PROVIDER_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
_LLM_REASON_CODES = SAFE_ERROR_CODES | frozenset(
    {
        "auth_failed",
        "endpoint_blocked",
        "provider_error",
        "unsupported_model",
    }
)


def _safe_identifier(value: object, pattern: re.Pattern[str]) -> str:
    if isinstance(value, str):
        stripped = value.strip()
        if pattern.fullmatch(stripped):
            return stripped
    return "unknown"


def _safe_reason(reason: str | None, *, default: str = "operation_failed") -> str:
    if isinstance(reason, str) and reason in _LLM_REASON_CODES:
        return reason
    return default


def _safe_request_id(value: object) -> str:
    if isinstance(value, UUID):
        return str(value)
    return ""


def _resolve_request_kind(explicit: str | None, request: LLMRequest) -> str:
    raw: object = explicit
    if raw is None:
        raw = getattr(request, "request_kind", None)
    if isinstance(raw, str):
        return raw if raw in _REQUEST_KINDS else "other"
    capture = request.capture
    if capture is not None and capture.stream.kind == "agentic_task_run":
        return "specialist"
    return "chat"


def _reasoning_tokens(usage: LLMUsage | None) -> int:
    if usage is None:
        return 0
    raw = getattr(usage, "reasoning_tokens", None)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return 0


def _compute_tps(output_tokens: int, duration_ms: int) -> float | None:
    if output_tokens <= 0 or duration_ms <= 0:
        return None
    return output_tokens / (duration_ms / 1000.0)


def _partial_tokens(
    prompt_estimate: int, received_chunks: list[str]
) -> tuple[int, int]:
    if not received_chunks:
        return 0, 0
    return prompt_estimate, _estimate_tokens("".join(received_chunks))


class _LLMRequestMetrics:
    """Monotonic per-attempt metrics for one ``llm.request.*`` lifecycle."""

    def __init__(
        self,
        *,
        request_id: UUID | None,
        provider_key: str,
        model: str,
        attempt: int,
        retry_index: int,
        request_kind: str,
        fallback_used: bool,
        fallback_reason: str | None,
        started: float,
    ) -> None:
        self._request_id = _safe_request_id(request_id)
        self._provider_key = _safe_identifier(provider_key, _PROVIDER_KEY_RE)
        self._model = _safe_identifier(model, _MODEL_RE)
        self._attempt = attempt
        self._retry_index = retry_index
        self._request_kind = request_kind
        self._fallback_used = fallback_used
        self._fallback_reason = (
            _safe_reason(fallback_reason, default="unknown")
            if fallback_reason is not None
            else None
        )
        self._started = started
        self._ttft_ms: int | None = None
        self._first_visible_ms: int | None = None
        self._terminal_logged = False

    def _elapsed_ms(self) -> int:
        return max(0, round((time.monotonic() - self._started) * 1000))

    def _fields(
        self,
        *,
        duration_ms: int,
        input_tokens: int,
        output_tokens: int,
        reasoning_tokens: int,
        tps: float | None,
        reason: str | None,
    ) -> dict[str, Any]:
        return {
            "request_id": self._request_id,
            "provider_key": self._provider_key,
            "model": self._model,
            "attempt": self._attempt,
            "retry_index": self._retry_index,
            "ttft_ms": self._ttft_ms,
            "first_visible_ms": self._first_visible_ms,
            "duration_ms": duration_ms,
            "tps": tps,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
            "request_kind": self._request_kind,
            "fallback_used": self._fallback_used,
            "fallback_reason": self._fallback_reason,
            "reason": reason,
        }

    def emit_started(self) -> None:
        duration_ms = self._elapsed_ms()
        _PROVIDER_LOGGER.emit(
            LLM_REQUEST_STARTED,
            level=LogLevel.INFO,
            outcome="ok",
            duration_ms=duration_ms,
            fields=self._fields(
                duration_ms=duration_ms,
                input_tokens=0,
                output_tokens=0,
                reasoning_tokens=0,
                tps=None,
                reason=None,
            ),
        )

    def record_token(self, *, visible: bool) -> int:
        elapsed = self._elapsed_ms()
        if self._ttft_ms is None:
            self._ttft_ms = elapsed
            if visible:
                self._first_visible_ms = elapsed
            _PROVIDER_LOGGER.emit(
                LLM_REQUEST_FIRST_TOKEN,
                level=LogLevel.INFO,
                outcome="ok",
                duration_ms=elapsed,
                fields=self._fields(
                    duration_ms=elapsed,
                    input_tokens=0,
                    output_tokens=0,
                    reasoning_tokens=0,
                    tps=None,
                    reason=None,
                ),
            )
        elif visible and self._first_visible_ms is None:
            self._first_visible_ms = elapsed
        return elapsed

    def _observe_metrics(
        self,
        *,
        outcome: str,
        reason: str | None,
        input_tokens: int,
        output_tokens: int,
        reasoning_tokens: int,
    ) -> None:
        """Record bounded-label Prometheus samples; never raise into a request."""

        try:
            provider = {"provider_key": self._provider_key}
            _LLM_REQUESTS_TOTAL.inc(
                {**provider, "outcome": outcome, "reason": reason or "none"}
            )
            duration_ms = self._elapsed_ms()
            _LLM_DURATION_SECONDS.observe(provider, duration_ms / 1000.0)
            if self._ttft_ms is not None:
                _LLM_TTFT_SECONDS.observe(provider, self._ttft_ms / 1000.0)
            tps = _compute_tps(output_tokens, duration_ms)
            if tps is not None:
                _LLM_OUTPUT_TPS.observe(provider, tps)
            if input_tokens > 0:
                _LLM_TOKENS_TOTAL.inc({**provider, "kind": "input"}, input_tokens)
            if output_tokens > 0:
                _LLM_TOKENS_TOTAL.inc({**provider, "kind": "output"}, output_tokens)
            if reasoning_tokens > 0:
                _LLM_TOKENS_TOTAL.inc(
                    {**provider, "kind": "reasoning"}, reasoning_tokens
                )
        except Exception:  # noqa: BLE001 - metrics must never break a request
            return

    def emit_finished(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        reasoning_tokens: int,
    ) -> None:
        if self._terminal_logged:
            return
        self._terminal_logged = True
        duration_ms = self._elapsed_ms()
        tps = _compute_tps(output_tokens, duration_ms)
        self._observe_metrics(
            outcome="ok",
            reason=None,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
        )
        _PROVIDER_LOGGER.emit(
            LLM_REQUEST_FINISHED,
            level=LogLevel.INFO,
            outcome="ok",
            duration_ms=duration_ms,
            terminal=True,
            fields=self._fields(
                duration_ms=duration_ms,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                tps=tps,
                reason=None,
            ),
        )

    def emit_failed(
        self,
        *,
        reason: str | None,
        input_tokens: int,
        output_tokens: int,
        reasoning_tokens: int,
    ) -> None:
        if self._terminal_logged:
            return
        self._terminal_logged = True
        safe_reason = _safe_reason(reason)
        duration_ms = self._elapsed_ms()
        tps = _compute_tps(output_tokens, duration_ms)
        self._observe_metrics(
            outcome="failed",
            reason=safe_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
        )
        _PROVIDER_LOGGER.emit(
            LLM_REQUEST_FAILED,
            level=LogLevel.WARNING,
            outcome="failed",
            reason=safe_reason,
            duration_ms=duration_ms,
            terminal=True,
            fields=self._fields(
                duration_ms=duration_ms,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                tps=tps,
                reason=safe_reason,
            ),
        )

    def emit_cancelled(
        self,
        *,
        reason: str | None,
        input_tokens: int,
        output_tokens: int,
        reasoning_tokens: int,
    ) -> None:
        if self._terminal_logged:
            return
        self._terminal_logged = True
        safe_reason = _safe_reason(reason, default="cancelled")
        duration_ms = self._elapsed_ms()
        tps = _compute_tps(output_tokens, duration_ms)
        self._observe_metrics(
            outcome="cancelled",
            reason=safe_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
        )
        _PROVIDER_LOGGER.emit(
            LLM_REQUEST_CANCELLED,
            level=LogLevel.INFO,
            outcome="cancelled",
            reason=safe_reason,
            duration_ms=duration_ms,
            terminal=True,
            fields=self._fields(
                duration_ms=duration_ms,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                tps=tps,
                reason=safe_reason,
            ),
        )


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
    version: int | None = None

    def __post_init__(self) -> None:
        if self.mode == "unlimited":
            if self.threshold is not None:
                raise ValueError("Unlimited usage policy must have threshold=None")
        else:
            if self.threshold is None or self.threshold < 0:
                raise ValueError("Soft or hard usage policy requires threshold >= 0")
        if self.version is not None and self.version < 1:
            raise ValueError("Usage policy version must be >= 1")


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
    pricing_version: int | None = None
    unit: UsageUnit = "tokens"
    audio_seconds: float | None = None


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
        pricing_version=route.policy.version,
        unit="tokens",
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

    async def stream(
        self, request: LLMRequest, request_kind: str | None = None
    ) -> AsyncGenerator[LLMEvent]:
        candidates = self._routes if self._allow_fallback else (self._routes[0],)
        last_error: Exception | None = None
        prompt_est = sum(_estimate_tokens(m.text) for m in request.messages)
        resolved_request_kind = _resolve_request_kind(request_kind, request)
        attempt = 0
        fallback_reason: str | None = None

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
                attempt += 1
                quota_metrics = _LLMRequestMetrics(
                    request_id=request.request_id,
                    provider_key=route.provider_key,
                    model=routed_request.model,
                    attempt=attempt,
                    retry_index=0,
                    request_kind=resolved_request_kind,
                    fallback_used=index > 0,
                    fallback_reason=fallback_reason if index > 0 else None,
                    started=time.monotonic(),
                )
                quota_metrics.emit_started()
                quota_metrics.emit_failed(
                    reason="quota_exceeded",
                    input_tokens=0,
                    output_tokens=0,
                    reasoning_tokens=0,
                )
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
                    fallback_reason = "quota_exceeded"
                    continue
                raise

            retry_index = 0
            while True:
                started = time.monotonic()
                attempt += 1
                metrics = _LLMRequestMetrics(
                    request_id=request.request_id,
                    provider_key=route.provider_key,
                    model=routed_request.model,
                    attempt=attempt,
                    retry_index=retry_index,
                    request_kind=resolved_request_kind,
                    fallback_used=index > 0,
                    fallback_reason=fallback_reason if index > 0 else None,
                    started=started,
                )
                metrics.emit_started()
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
                                    metrics.record_token(visible=bool(event.text))
                                    if ttft_ms is None:
                                        ttft_ms = int(
                                            (time.monotonic() - started) * 1000
                                        )
                                    received_chunks.append(event.text)
                                    yield event
                                elif isinstance(event, LLMToolCallDelta):
                                    metrics.record_token(visible=False)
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
                                    metrics.emit_finished(
                                        input_tokens=p_tok,
                                        output_tokens=c_tok,
                                        reasoning_tokens=_reasoning_tokens(usage),
                                    )
                                    yield event
                                    return
                except LLMGatewayBusy:
                    # Never bypass an active or unknown-status slot by switching providers.
                    metrics.emit_failed(
                        reason="unavailable",
                        input_tokens=0,
                        output_tokens=0,
                        reasoning_tokens=0,
                    )
                    raise
                except LLMRateLimited as exc:
                    outcome, err_code = _classify_route_error(exc)
                    partial_in, partial_out = _partial_tokens(
                        prompt_est, received_chunks
                    )
                    metrics.emit_failed(
                        reason=err_code,
                        input_tokens=partial_in,
                        output_tokens=partial_out,
                        reasoning_tokens=0,
                    )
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
                        fallback_reason = err_code
                        break
                    raise
                except (
                    UnsupportedLLMModel,
                    LLMAuthenticationError,
                    LLMEndpointBlocked,
                ) as exc:
                    outcome, err_code = _classify_route_error(exc)
                    partial_in, partial_out = _partial_tokens(
                        prompt_est, received_chunks
                    )
                    metrics.emit_failed(
                        reason=err_code,
                        input_tokens=partial_in,
                        output_tokens=partial_out,
                        reasoning_tokens=0,
                    )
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
                        fallback_reason = err_code
                        break
                    raise
                except (LLMTimeout, LLMRequestCancelled, LLMProviderError) as exc:
                    outcome, err_code = _classify_route_error(exc)
                    c_est = _estimate_tokens("".join(received_chunks))
                    p_used = prompt_est if received_chunks else 0
                    partial_in, partial_out = _partial_tokens(
                        prompt_est, received_chunks
                    )
                    if outcome == "cancelled":
                        metrics.emit_cancelled(
                            reason=err_code,
                            input_tokens=partial_in,
                            output_tokens=partial_out,
                            reasoning_tokens=0,
                        )
                    else:
                        metrics.emit_failed(
                            reason=err_code,
                            input_tokens=partial_in,
                            output_tokens=partial_out,
                            reasoning_tokens=0,
                        )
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
                except asyncio.CancelledError:
                    partial_in, partial_out = _partial_tokens(
                        prompt_est, received_chunks
                    )
                    metrics.emit_cancelled(
                        reason="cancelled",
                        input_tokens=partial_in,
                        output_tokens=partial_out,
                        reasoning_tokens=0,
                    )
                    raise
                except GeneratorExit:
                    partial_in, partial_out = _partial_tokens(
                        prompt_est, received_chunks
                    )
                    metrics.emit_cancelled(
                        reason="cancelled",
                        input_tokens=partial_in,
                        output_tokens=partial_out,
                        reasoning_tokens=0,
                    )
                    raise
                except Exception as exc:
                    _, safe_code = classify_exception(exc)
                    partial_in, partial_out = _partial_tokens(
                        prompt_est, received_chunks
                    )
                    metrics.emit_failed(
                        reason=safe_code,
                        input_tokens=partial_in,
                        output_tokens=partial_out,
                        reasoning_tokens=0,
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
