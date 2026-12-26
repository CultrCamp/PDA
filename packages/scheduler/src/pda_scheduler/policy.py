"""Priority, aging, retry, and budget policy helpers."""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pda_scheduler.model import JobBudget, JobUsage, Priority


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay_ms: int = 1000
    max_delay_ms: int = 60_000
    jitter_ratio: float = 0.25

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or self.max_attempts < 1:
            raise ValueError("max_attempts must be an integer >= 1")
        if type(self.base_delay_ms) is not int or self.base_delay_ms < 0:
            raise ValueError("base_delay_ms must be an integer >= 0")
        if type(self.max_delay_ms) is not int or self.max_delay_ms < 0:
            raise ValueError("max_delay_ms must be an integer >= 0")
        if self.max_delay_ms < self.base_delay_ms:
            raise ValueError("max_delay_ms must be >= base_delay_ms")
        if not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("jitter_ratio must be within [0, 1]")


@dataclass(frozen=True, slots=True)
class SchedulerPolicy:
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    lease_seconds: float = 30.0
    aging_interval_seconds: float = 60.0
    aging_max_steps: int = 2

    def __post_init__(self) -> None:
        if not isinstance(self.retry, RetryPolicy):
            raise TypeError("retry must be a RetryPolicy")
        if self.lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        if self.aging_interval_seconds <= 0:
            raise ValueError("aging_interval_seconds must be positive")
        if type(self.aging_max_steps) is not int or self.aging_max_steps < 0:
            raise ValueError("aging_max_steps must be an integer >= 0")


def effective_priority(
    priority: Priority,
    waited_seconds: float = 0.0,
    policy: SchedulerPolicy | None = None,
) -> Priority:
    resolved = priority if isinstance(priority, Priority) else Priority(priority)
    active_policy = policy if policy is not None else SchedulerPolicy()
    if waited_seconds < 0:
        waited_seconds = 0.0
    if resolved.rank <= 1:
        return resolved
    steps = int(waited_seconds // active_policy.aging_interval_seconds)
    steps = min(steps, active_policy.aging_max_steps)
    rank = max(1, resolved.rank - steps)
    return Priority(f"P{rank}")


def retry_due_at(
    now: datetime,
    attempt: int,
    policy: RetryPolicy,
    *,
    rng: Callable[[], float] | None = None,
) -> datetime:
    if type(attempt) is not int or attempt < 1:
        raise ValueError("attempt must be an integer >= 1")
    delay_ms = float(policy.base_delay_ms) * (2 ** (attempt - 1))
    delay_ms = min(delay_ms, float(policy.max_delay_ms))
    if policy.jitter_ratio > 0:
        sample = rng() if rng is not None else random.random()
        sample = min(max(float(sample), 0.0), 1.0)
        delay_ms = min(
            float(policy.max_delay_ms),
            delay_ms * (1.0 + policy.jitter_ratio * sample),
        )
    return now + timedelta(milliseconds=delay_ms)


def budget_exhausted(budget: JobBudget | None, usage: JobUsage) -> bool:
    if budget is None:
        return False
    if budget.max_tokens is not None and usage.tokens >= budget.max_tokens:
        return True
    if budget.max_time_ms is not None and usage.time_ms >= budget.max_time_ms:
        return True
    if (
        budget.max_cost_micros is not None
        and usage.cost_micros >= budget.max_cost_micros
    ):
        return True
    return budget.max_calls is not None and usage.calls >= budget.max_calls
