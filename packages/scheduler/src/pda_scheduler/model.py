"""Scheduler domain models and errors."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    RETRY_WAIT = "retry_wait"
    CANCEL_PENDING = "cancel_pending"
    CANCELLED = "cancelled"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"

    @property
    def is_terminal(self) -> bool:
        return self in {
            JobState.CANCELLED,
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.DEAD_LETTER,
        }


class Priority(StrEnum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"
    P4 = "P4"
    P5 = "P5"
    P6 = "P6"

    @property
    def rank(self) -> int:
        return int(self.value[1:])


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _require_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _require_aware(value: Any, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value


def _optional_aware(value: Any, name: str) -> None:
    if value is not None:
        _require_aware(value, name)


@dataclass(frozen=True, slots=True)
class JobBudget:
    max_tokens: int | None = None
    max_time_ms: int | None = None
    max_cost_micros: int | None = None
    max_calls: int | None = None

    def __post_init__(self) -> None:
        values = {
            "max_tokens": self.max_tokens,
            "max_time_ms": self.max_time_ms,
            "max_cost_micros": self.max_cost_micros,
            "max_calls": self.max_calls,
        }
        for name, value in values.items():
            if value is not None:
                _require_int(value, name)
        if all(value is None for value in values.values()):
            raise ValueError("job budget requires at least one limit")


@dataclass(frozen=True, slots=True)
class JobUsage:
    tokens: int = 0
    time_ms: int = 0
    cost_micros: int = 0
    calls: int = 0

    def __post_init__(self) -> None:
        _require_int(self.tokens, "tokens")
        _require_int(self.time_ms, "time_ms")
        _require_int(self.cost_micros, "cost_micros")
        _require_int(self.calls, "calls")


@dataclass(frozen=True, slots=True)
class NewJob:
    kind: str
    idempotency_key: str
    priority: Priority | None = None
    parent_job_id: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)
    budget: JobBudget | None = None
    request_id: str | None = None
    trace_id: str | None = None
    due_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_non_empty_str(self.kind, "kind")
        _require_non_empty_str(self.idempotency_key, "idempotency_key")
        if self.priority is not None and not isinstance(self.priority, Priority):
            try:
                object.__setattr__(self, "priority", Priority(self.priority))
            except (TypeError, ValueError) as error:
                raise ValueError(f"unknown priority: {self.priority!r}") from error
        if self.parent_job_id is not None:
            _require_non_empty_str(self.parent_job_id, "parent_job_id")
        if self.request_id is not None:
            _require_non_empty_str(self.request_id, "request_id")
        if self.trace_id is not None:
            _require_non_empty_str(self.trace_id, "trace_id")
        if self.budget is not None and not isinstance(self.budget, JobBudget):
            raise TypeError("budget must be a JobBudget")
        _optional_aware(self.due_at, "due_at")
        if not isinstance(self.payload, Mapping):
            raise TypeError("payload must be a mapping")
        try:
            object.__setattr__(self, "payload", dict(self.payload))
        except (TypeError, ValueError) as error:
            raise ValueError("payload must be copyable") from error
        self._canonical_material()

    def _canonical_material(self) -> str:
        material = {
            "kind": self.kind,
            "payload": self.payload,
            "parent_job_id": self.parent_job_id,
            "request_id": self.request_id,
            "priority": self.priority.value if self.priority is not None else None,
        }
        try:
            return json.dumps(
                material,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
        except (TypeError, ValueError) as error:
            raise ValueError("payload must be JSON serializable") from error

    @property
    def idempotency_hash(self) -> str:
        canonical = self._canonical_material()
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Job:
    id: str
    kind: str
    idempotency_key: str
    idempotency_hash: str
    payload: Mapping[str, Any]
    priority_base: Priority
    priority_effective: Priority
    state: JobState
    sequence: int
    created_at: datetime
    updated_at: datetime
    parent_job_id: str | None = None
    request_id: str | None = None
    trace_id: str | None = None
    due_at: datetime | None = None
    attempts: int = 0
    lease_owner: str | None = None
    lease_epoch: int = 0
    lease_expires_at: datetime | None = None
    budget: JobBudget | None = None
    usage: JobUsage = field(default_factory=JobUsage)
    checkpoint_ref: str | None = None
    last_error_code: str | None = None
    next_attempt_at: datetime | None = None
    paused_reason: str | None = None
    cancel_reason: str | None = None
    result_ref: str | None = None
    version: int = 0

    def __post_init__(self) -> None:
        _require_non_empty_str(self.id, "id")
        _require_non_empty_str(self.kind, "kind")
        _require_non_empty_str(self.idempotency_key, "idempotency_key")
        _require_non_empty_str(self.idempotency_hash, "idempotency_hash")
        if not isinstance(self.priority_base, Priority):
            object.__setattr__(self, "priority_base", Priority(self.priority_base))
        if not isinstance(self.priority_effective, Priority):
            object.__setattr__(
                self, "priority_effective", Priority(self.priority_effective)
            )
        if not isinstance(self.state, JobState):
            object.__setattr__(self, "state", JobState(self.state))
        _require_int(self.sequence, "sequence")
        _require_int(self.attempts, "attempts")
        _require_int(self.lease_epoch, "lease_epoch")
        _require_int(self.version, "version")
        _require_aware(self.created_at, "created_at")
        _require_aware(self.updated_at, "updated_at")
        _optional_aware(self.due_at, "due_at")
        _optional_aware(self.lease_expires_at, "lease_expires_at")
        _optional_aware(self.next_attempt_at, "next_attempt_at")
        if self.lease_owner is not None:
            _require_non_empty_str(self.lease_owner, "lease_owner")
        if self.budget is not None and not isinstance(self.budget, JobBudget):
            raise TypeError("budget must be a JobBudget")
        if not isinstance(self.usage, JobUsage):
            raise TypeError("usage must be a JobUsage")
        if not isinstance(self.payload, Mapping):
            raise TypeError("payload must be a mapping")


@dataclass(frozen=True, slots=True)
class JobLease:
    job_id: str
    owner: str
    epoch: int
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_non_empty_str(self.job_id, "job_id")
        _require_non_empty_str(self.owner, "owner")
        _require_int(self.epoch, "epoch")
        _optional_aware(self.expires_at, "expires_at")


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    job: Job
    created: bool


@dataclass(frozen=True, slots=True)
class InboxKey:
    consumer: str
    event_id: str

    def __post_init__(self) -> None:
        _require_non_empty_str(self.consumer, "consumer")
        _require_non_empty_str(self.event_id, "event_id")


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    retried: tuple[str, ...] = ()
    dead_lettered: tuple[str, ...] = ()
    cancel_pending: tuple[str, ...] = ()


class AgentRunStatus(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class AgentRunStart:
    trace_id: str
    job_id: str
    role: str
    prompt_version: int
    prompt_sha256: str
    input_refs: tuple[str, ...] = ()
    request_id: str | None = None
    status: AgentRunStatus = AgentRunStatus.STARTED

    def __post_init__(self) -> None:
        _require_non_empty_str(self.trace_id, "trace_id")
        _require_non_empty_str(self.job_id, "job_id")
        _require_non_empty_str(self.role, "role")
        _require_int(self.prompt_version, "prompt_version", minimum=1)
        _require_non_empty_str(self.prompt_sha256, "prompt_sha256")
        if self.request_id is not None:
            _require_non_empty_str(self.request_id, "request_id")
        if not isinstance(self.status, AgentRunStatus):
            object.__setattr__(self, "status", AgentRunStatus(self.status))
        refs = tuple(self.input_refs)
        for ref in refs:
            _require_non_empty_str(ref, "input_ref")
        object.__setattr__(self, "input_refs", refs)


@dataclass(frozen=True, slots=True)
class InMemoryOutboxEvent:
    event_id: str
    topic: str
    payload: Mapping[str, Any]
    created_at: datetime
    schema_version: int = 1
    trace_id: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty_str(self.event_id, "event_id")
        _require_non_empty_str(self.topic, "topic")
        _require_int(self.schema_version, "schema_version", minimum=1)
        _require_aware(self.created_at, "created_at")
        if self.trace_id is not None:
            _require_non_empty_str(self.trace_id, "trace_id")
        if not isinstance(self.payload, Mapping):
            raise TypeError("payload must be a mapping")
        object.__setattr__(self, "payload", dict(self.payload))


class JobError(Exception):
    code = "JOB_ERROR"

    def __init__(self, message: str = "") -> None:
        super().__init__(message or self.code)


class JobMissing(JobError):
    code = "JOB_MISSING"


class JobConflict(JobError):
    code = "JOB_CONFLICT"


class LeaseLost(JobError):
    code = "LEASE_LOST"


class JobUnavailable(JobError):
    code = "JOB_UNAVAILABLE"
