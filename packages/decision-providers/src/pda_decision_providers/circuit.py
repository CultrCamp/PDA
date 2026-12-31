"""Per-provider circuit breaker (ADR-022, NFR-02)."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from enum import StrEnum

from pda_decision_providers.config import CircuitBreakerConfig


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(Exception):
    """Raised when the circuit is open and the call is rejected."""


class CircuitBreaker:
    def __init__(
        self,
        config: CircuitBreakerConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._outcomes: deque[tuple[float, bool]] = deque()
        self._opened_at: float | None = None
        self._half_open_calls = 0

    @property
    def state(self) -> CircuitState:
        return self._state

    def update_config(self, config: CircuitBreakerConfig) -> None:
        """Apply new thresholds without resetting the current circuit state."""
        self._config = config

    def _prune(self, now: float) -> None:
        cutoff = now - self._config.window_seconds
        while self._outcomes and self._outcomes[0][0] < cutoff:
            self._outcomes.popleft()

    def allow(self) -> None:
        now = self._clock()
        if self._state == CircuitState.OPEN:
            if (
                self._opened_at is not None
                and now - self._opened_at >= self._config.recovery_timeout_seconds
            ):
                self._state = CircuitState.HALF_OPEN
                self._half_open_calls = 0
            else:
                raise CircuitOpenError("Circuit breaker is open")
        if self._state == CircuitState.HALF_OPEN:
            if self._half_open_calls >= self._config.half_open_max_calls:
                raise CircuitOpenError("Circuit breaker is half-open and busy")
            self._half_open_calls += 1

    def release_probe(self) -> None:
        if self._state == CircuitState.HALF_OPEN and self._half_open_calls > 0:
            self._half_open_calls -= 1

    def record_success(self) -> None:
        now = self._clock()
        self._outcomes.append((now, True))
        self._prune(now)
        if self._state == CircuitState.HALF_OPEN:
            self._state = CircuitState.CLOSED
            self._outcomes.clear()

    def record_failure(self) -> None:
        now = self._clock()
        self._outcomes.append((now, False))
        self._prune(now)
        if self._state == CircuitState.HALF_OPEN:
            self._state = CircuitState.OPEN
            self._opened_at = now
            return
        if self._state == CircuitState.CLOSED:
            total = len(self._outcomes)
            failures = sum(1 for _, ok in self._outcomes if not ok)
            if (
                total >= self._config.minimum_calls
                and failures / total >= self._config.failure_rate_threshold
            ):
                self._state = CircuitState.OPEN
                self._opened_at = now
