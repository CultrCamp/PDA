"""Shared resilience layer for decision provider adapters (ADR-022)."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

import httpx2

from pda_decision_providers.auth import auth_headers
from pda_decision_providers.circuit import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
)
from pda_decision_providers.config import (
    AuthConfig,
    CircuitBreakerConfig,
    FallbackConfig,
    FallbackStrategy,
    QueueConfig,
    RetryConfig,
)
from pda_decision_providers.errors import (
    DecisionError,
    DecisionErrorCode,
    DecisionInternalError,
    DecisionProviderUnavailable,
    DecisionQueueFull,
    DecisionTimeout,
    DecisionUnauthorized,
    UnsupportedError,
)
from pda_decision_providers.metrics import DecisionMetrics
from pda_decision_providers.model import (
    CanonicalDecisionAudit,
    CanonicalDecisionRequest,
    CanonicalDecisionResponse,
    DecisionOutcome,
    ProviderHealthStatus,
)
from pda_decision_providers.redaction import mask_features
from pda_request_queue import RequestQueue, RequestQueueFull

logger = logging.getLogger(__name__)

_TIMEOUT_BUFFER_SECONDS = 0.02
# Health probes include DNS validation, TLS handshake and HTTP, so they need a
# dedicated budget rather than the tiny per-decision call timeout.
_MIN_HEALTH_TIMEOUT_SECONDS = 2.0
_MAX_HEALTH_TIMEOUT_SECONDS = 10.0
_RETRYABLE = frozenset(
    {
        DecisionErrorCode.PROVIDER_UNAVAILABLE,
        DecisionErrorCode.RATE_LIMITED,
    }
)
# Client-fault codes never count toward the circuit breaker's failure rate.
_BREAKER_EXEMPT = frozenset(
    {
        DecisionErrorCode.INVALID_INPUT,
        DecisionErrorCode.UNAUTHORIZED,
        DecisionErrorCode.MODEL_NOT_FOUND,
        DecisionErrorCode.QUEUE_FULL,
    }
)

type Sleep = Callable[[float], Awaitable[None]]


class BaseDecisionProvider(ABC):
    """Implements queue, circuit breaker, retry, timeout, fallback and metrics.

    Subclasses implement :meth:`_send` and :meth:`_health`.
    """

    def __init__(
        self,
        *,
        provider_id: str,
        timeout_ms: int,
        max_timeout_ms: int,
        retry: RetryConfig,
        circuit: CircuitBreakerConfig,
        fallback: FallbackConfig,
        queue: QueueConfig,
        auth: AuthConfig,
        metrics: DecisionMetrics,
        pii_features: tuple[str, ...] = (),
        shadow_provider_id: str | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.provider_id = provider_id
        self._timeout_ms = timeout_ms
        self._max_timeout_ms = max_timeout_ms
        self._retry = retry
        self._fallback = fallback
        self._auth = auth
        self._metrics = metrics
        self._pii_features = pii_features
        self._shadow_provider_id = shadow_provider_id
        self._sleep = sleep
        self._breaker = CircuitBreaker(circuit)
        self._queue = RequestQueue(
            queue,
            on_change=lambda depth, inflight, rejected: metrics.record_queue(
                provider_id, depth=depth, inflight=inflight, rejected=rejected
            ),
        )

    # -- public contract ---------------------------------------------------

    def update_queue_config(self, config: QueueConfig) -> None:
        """Apply concurrency/buffer settings without dropping queued work."""
        self._queue.update_config(config)

    def update_fallback_config(self, config: FallbackConfig) -> None:
        self._fallback = config

    def update_auth_config(self, config: AuthConfig) -> None:
        self._auth = config

    def update_retry_config(self, config: RetryConfig) -> None:
        self._retry = config

    def update_circuit_config(self, config: CircuitBreakerConfig) -> None:
        self._breaker.update_config(config)

    async def evaluate(
        self, request: CanonicalDecisionRequest
    ) -> CanonicalDecisionResponse:
        return await self._submit(lambda: self._evaluate_guarded(request))

    async def batch_evaluate(
        self, requests: list[CanonicalDecisionRequest]
    ) -> list[CanonicalDecisionResponse]:
        return [await self.evaluate(request) for request in requests]

    async def get_decision(self, decision_id: str) -> CanonicalDecisionAudit:
        raise UnsupportedError("get_decision is not supported by this provider")

    async def health_check(self) -> ProviderHealthStatus:
        return await self._submit(self._health)

    # -- resilience pipeline ----------------------------------------------

    async def _submit[T](self, job: Callable[[], Awaitable[T]]) -> T:
        try:
            return await self._queue.submit(job)
        except RequestQueueFull as exc:
            raise DecisionQueueFull("Decision provider queue is full") from exc

    async def _evaluate_guarded(
        self, request: CanonicalDecisionRequest
    ) -> CanonicalDecisionResponse:
        start = time.perf_counter()
        model_id = request.target.model_id
        try:
            self._breaker.allow()
        except CircuitOpenError:
            self._metrics.record_circuit_state(
                self.provider_id, self._breaker.state.value
            )
            return await self._fallback_or_raise(
                request,
                DecisionProviderUnavailable("Circuit breaker is open"),
                reason="circuit_open",
            )

        probe_admitted = self._breaker.state is CircuitState.HALF_OPEN
        outcome_recorded = False
        try:
            self._metrics.record_circuit_state(
                self.provider_id, self._breaker.state.value
            )
            response = await self._retry_loop(request)
            self._breaker.record_success()
            outcome_recorded = True
            self._metrics.record_circuit_state(
                self.provider_id, self._breaker.state.value
            )
            latency_ms = int((time.perf_counter() - start) * 1000)
            self._metrics.record_request(
                provider_id=self.provider_id,
                model_id=model_id,
                outcome=response.outcome,
                latency_ms=latency_ms,
            )
            self._log_request(request, response.outcome)
            return response
        except DecisionError as exc:
            if exc.code not in _BREAKER_EXEMPT:
                self._breaker.record_failure()
                outcome_recorded = True
                self._metrics.record_circuit_state(
                    self.provider_id, self._breaker.state.value
                )
            if exc.code in _RETRYABLE:
                return await self._fallback_or_raise(request, exc)
            self._metrics.record_request(
                provider_id=self.provider_id,
                model_id=model_id,
                outcome="error",
                error_code=str(exc.code),
            )
            self._log_request(request, "error", error_code=str(exc.code))
            raise
        finally:
            if probe_admitted and not outcome_recorded:
                self._breaker.release_probe()

    async def _retry_loop(
        self, request: CanonicalDecisionRequest
    ) -> CanonicalDecisionResponse:
        attempt = 0
        while True:
            try:
                return await self._send_with_timeout(request)
            except DecisionError as exc:
                if exc.code not in _RETRYABLE or attempt >= self._retry.max_retries:
                    raise
                delay = self._backoff_delay(attempt, exc)
                attempt += 1
                await self._sleep(delay)

    def _backoff_delay(self, attempt: int, exc: DecisionError) -> float:
        retry_after = exc.retry_after_seconds
        if retry_after is not None:
            return min(retry_after, self._retry.max_delay_seconds)
        base = min(
            self._retry.max_delay_seconds,
            self._retry.base_delay_seconds * (2**attempt),
        )
        jitter = base * self._retry.jitter * random.random()
        return base + jitter

    async def _send_with_timeout(
        self, request: CanonicalDecisionRequest
    ) -> CanonicalDecisionResponse:
        budget_ms = self._clamp_timeout(request)
        socket_timeout = budget_ms / 1000 + _TIMEOUT_BUFFER_SECONDS
        try:
            return await asyncio.wait_for(
                self._send(request, socket_timeout=socket_timeout),
                timeout=budget_ms / 1000,
            )
        except TimeoutError as exc:
            raise DecisionTimeout("Decision provider call timed out") from exc

    def _clamp_timeout(self, request: CanonicalDecisionRequest) -> int:
        requested = request.options.timeout_ms
        if requested is None:
            return min(self._timeout_ms, self._max_timeout_ms)
        return min(requested, self._max_timeout_ms, self._timeout_ms)

    # -- fallback ----------------------------------------------------------

    def secondary_provider_id(self) -> str | None:
        """Provider to fail over to when the fallback strategy is secondary_provider."""
        if self._fallback.strategy is FallbackStrategy.SECONDARY_PROVIDER:
            return self._fallback.secondary_provider_id
        return None

    def shadow_provider_id(self) -> str | None:
        """Provider that receives a duplicate call when shadow mode is enabled."""
        return self._shadow_provider_id

    async def _fallback_or_raise(
        self,
        request: CanonicalDecisionRequest,
        exc: DecisionError,
        *,
        reason: str | None = None,
    ) -> CanonicalDecisionResponse:
        strategy = self._fallback.strategy
        if strategy in (
            FallbackStrategy.FAIL_FAST,
            FallbackStrategy.SECONDARY_PROVIDER,
        ):
            # secondary_provider is handled by DecisionClient, which re-raises
            # and fails over; fail_fast propagates the error to the caller.
            raise exc
        return await self._fallback_response(request, reason=reason or str(exc.code))

    async def _fallback_response(
        self, request: CanonicalDecisionRequest, *, reason: str
    ) -> CanonicalDecisionResponse:
        self._metrics.record_fallback(self.provider_id, self._fallback.strategy)
        try:
            outcome = DecisionOutcome(self._fallback.default_outcome)
        except ValueError as exc:
            raise DecisionInternalError("Fallback default outcome is invalid") from exc
        return CanonicalDecisionResponse(
            decision_id=f"fallback-{request.request_id or 'local'}",
            provider_id=self.provider_id,
            model_version=request.target.model_version,
            outcome=outcome,
            score=0.0,
            raw_metadata={"fallback": True, "reason": reason},
        )

    # -- logging -----------------------------------------------------------

    def _log_request(
        self,
        request: CanonicalDecisionRequest,
        outcome: str,
        *,
        error_code: str = "",
    ) -> None:
        logger.info(
            "decision_request trace_id=%s request_id=%s provider_id=%s outcome=%s "
            "error_code=%s features=%s",
            request.trace_id,
            request.request_id,
            self.provider_id,
            outcome,
            error_code,
            mask_features(request.features, self._pii_features),
            extra={
                "trace_id": request.trace_id,
                "request_id": request.request_id,
                "provider_id": self.provider_id,
                "outcome": outcome,
                "error_code": error_code,
            },
        )

    # -- health probing ----------------------------------------------------

    async def _probe_health(
        self,
        *,
        base_url: str,
        health_path: str | None,
        decision_url: str,
        timeout_ms: int,
        client_factory: Callable[[float, str], Awaitable[httpx2.AsyncClient]],
    ) -> ProviderHealthStatus:
        headers = {"Accept": "application/json"}
        headers.update(auth_headers(self._auth))
        timeout = min(
            max(timeout_ms / 1000, _MIN_HEALTH_TIMEOUT_SECONDS),
            _MAX_HEALTH_TIMEOUT_SECONDS,
        )
        root = base_url.rstrip("/")
        target = f"{root}{health_path}" if health_path else root
        try:
            async with asyncio.timeout(timeout):
                async with await client_factory(timeout, target) as client:
                    response = await client.get(target, headers=headers)
                if not health_path and response.status_code in (404, 405):
                    async with await client_factory(
                        timeout, decision_url
                    ) as fallback_client:
                        response = await fallback_client.get(
                            decision_url, headers=headers
                        )
                    return self._health_status(
                        response.status_code, allow_method_not_allowed=True
                    )
                return self._health_status(response.status_code)
        except (TimeoutError, httpx2.TimeoutException) as exc:
            raise DecisionTimeout("Decision provider health check timed out") from exc
        except httpx2.HTTPError as exc:
            raise DecisionProviderUnavailable(
                "Decision provider health check transport failed"
            ) from exc

    def _health_status(
        self, status_code: int, *, allow_method_not_allowed: bool = False
    ) -> ProviderHealthStatus:
        if status_code in (401, 403):
            raise DecisionUnauthorized("Decision provider rejected credentials")
        if status_code >= 500:
            raise DecisionProviderUnavailable(
                f"Decision provider returned HTTP {status_code}"
            )
        # Redirects are never followed (clients set follow_redirects=False), so
        # a 3xx response still proves the configured endpoint is reachable.
        healthy = 200 <= status_code < 400 or (
            allow_method_not_allowed and status_code == 405
        )
        return ProviderHealthStatus(provider_id=self.provider_id, healthy=healthy)

    # -- subclass hooks ----------------------------------------------------

    @abstractmethod
    async def _send(
        self, request: CanonicalDecisionRequest, *, socket_timeout: float
    ) -> CanonicalDecisionResponse: ...

    @abstractmethod
    async def _health(self) -> ProviderHealthStatus: ...
