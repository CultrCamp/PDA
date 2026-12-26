"""Priority job scheduler with leases, retries, budgets, and cancellation."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Self
from uuid import uuid4

from pda_scheduler.memory import InMemoryJobRepository
from pda_scheduler.model import (
    EnqueueResult,
    InboxKey,
    InMemoryOutboxEvent,
    Job,
    JobBudget,
    JobConflict,
    JobLease,
    JobMissing,
    JobState,
    JobUnavailable,
    JobUsage,
    LeaseLost,
    NewJob,
    Priority,
    ReconcileReport,
)
from pda_scheduler.policy import (
    SchedulerPolicy,
    budget_exhausted,
    effective_priority,
    retry_due_at,
)
from pda_scheduler.repository import JobRepository


def _require_non_empty(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def job_version(job: Job) -> int:
    """Return an opaque optimistic-concurrency version for one job snapshot."""
    material = {
        "id": job.id,
        "state": job.state.value,
        "priority": job.priority_effective.value,
        "attempts": job.attempts,
        "lease_owner": job.lease_owner,
        "lease_epoch": job.lease_epoch,
        "lease_expires_at": (
            job.lease_expires_at.isoformat()
            if job.lease_expires_at is not None
            else None
        ),
        "budget": (
            {
                "max_tokens": job.budget.max_tokens,
                "max_time_ms": job.budget.max_time_ms,
                "max_cost_micros": job.budget.max_cost_micros,
                "max_calls": job.budget.max_calls,
            }
            if job.budget is not None
            else None
        ),
        "usage": {
            "tokens": job.usage.tokens,
            "time_ms": job.usage.time_ms,
            "cost_micros": job.usage.cost_micros,
            "calls": job.usage.calls,
        },
        "checkpoint_ref": job.checkpoint_ref,
        "last_error_code": job.last_error_code,
        "next_attempt_at": (
            job.next_attempt_at.isoformat() if job.next_attempt_at is not None else None
        ),
        "paused_reason": job.paused_reason,
        "cancel_reason": job.cancel_reason,
        "result_ref": job.result_ref,
        "updated_at": job.updated_at.isoformat(),
    }
    digest = hashlib.sha256(
        json.dumps(
            material,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)


class PriorityJobScheduler:
    def __init__(
        self,
        repository: JobRepository | None = None,
        *,
        policy: SchedulerPolicy | None = None,
        clock: Callable[[], datetime] | None = None,
        rng: Callable[[], float] | None = None,
    ) -> None:
        self._repo = repository if repository is not None else InMemoryJobRepository()
        self._policy = policy if policy is not None else SchedulerPolicy()
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._rng = rng

    @property
    def repository(self) -> JobRepository:
        return self._repo

    @property
    def policy(self) -> SchedulerPolicy:
        return self._policy

    @property
    def clock(self) -> Callable[[], datetime]:
        return self._clock

    def close(self) -> None:
        self._repo.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _now(self, now: datetime | None) -> datetime:
        value = now if now is not None else self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError("scheduler clock must return a timezone-aware datetime")
        return value.astimezone(UTC)

    def _require_job(self, job_id: str) -> Job:
        _require_non_empty(job_id, "job_id")
        job = self._repo.get(job_id)
        if job is None:
            raise JobMissing(f"job not found: {job_id}")
        return job

    def _emit(self, job: Job, topic: str, now: datetime) -> None:
        event = InMemoryOutboxEvent(
            event_id=str(uuid4()),
            topic=topic,
            payload={
                "job_id": job.id,
                "kind": job.kind,
                "state": job.state.value,
                "priority": job.priority_effective.value,
                "attempts": job.attempts,
            },
            created_at=now,
            schema_version=1,
            trace_id=job.trace_id,
        )
        self._repo.append_outbox(event)

    def _require_lease(
        self,
        job: Job,
        lease: JobLease,
        now: datetime,
        *,
        state: JobState = JobState.RUNNING,
    ) -> None:
        if job.state is not state:
            raise LeaseLost(f"job {job.id} is {job.state.value}, not {state.value}")
        if (
            lease.job_id != job.id
            or job.lease_owner != lease.owner
            or job.lease_epoch != lease.epoch
            or lease.epoch < 1
        ):
            raise LeaseLost(f"stale lease for job {job.id}")
        if job.lease_expires_at is None or now >= job.lease_expires_at:
            raise LeaseLost(f"lease expired for job {job.id}")

    def enqueue(self, request: NewJob, *, now: datetime | None = None) -> EnqueueResult:
        resolved_now = self._now(now)
        with self._repo.transaction():
            existing = self._repo.find_by_idempotency_key(request.idempotency_key)
            if existing is not None:
                if existing.idempotency_hash != request.idempotency_hash:
                    raise JobConflict(
                        "idempotency key reused with different request content"
                    )
                return EnqueueResult(job=existing, created=False)

            if request.parent_job_id is not None:
                parent = self._repo.get(request.parent_job_id)
                if parent is None:
                    raise JobMissing(f"parent job not found: {request.parent_job_id}")
                inherited = parent.priority_effective
                if request.priority is not None and request.priority != inherited:
                    raise JobConflict(
                        "child priority must match inherited parent priority"
                    )
                priority = inherited
            else:
                priority = (
                    request.priority if request.priority is not None else Priority.P2
                )

            sequence = self._repo.next_sequence()
            job = Job(
                id=str(uuid4()),
                kind=request.kind,
                idempotency_key=request.idempotency_key,
                idempotency_hash=request.idempotency_hash,
                payload=dict(request.payload),
                priority_base=priority,
                priority_effective=priority,
                state=JobState.QUEUED,
                sequence=sequence,
                created_at=resolved_now,
                updated_at=resolved_now,
                parent_job_id=request.parent_job_id,
                request_id=request.request_id,
                trace_id=request.trace_id,
                due_at=request.due_at,
                budget=request.budget,
                usage=JobUsage(),
            )
            stored = self._repo.put(job)
            self._emit(stored, "job.enqueued", resolved_now)
            return EnqueueResult(job=stored, created=True)

    def claim(
        self,
        owner: str,
        *,
        now: datetime | None = None,
        kinds: Collection[str] | None = None,
    ) -> tuple[Job, JobLease] | None:
        _require_non_empty(owner, "owner")
        resolved_now = self._now(now)
        with self._repo.transaction():
            candidates: list[tuple[int, int, Job, Priority]] = []
            for job in self._repo.list_jobs(
                states=(JobState.QUEUED, JobState.RETRY_WAIT),
                for_update=True,
                kinds=kinds,
            ):
                if (
                    job.next_attempt_at is not None
                    and job.next_attempt_at > resolved_now
                ):
                    continue
                if job.due_at is not None and job.due_at > resolved_now:
                    continue
                waited = max((resolved_now - job.created_at).total_seconds(), 0.0)
                effective = effective_priority(job.priority_base, waited, self._policy)
                candidates.append((effective.rank, job.sequence, job, effective))
            if not candidates:
                return None
            candidates.sort(key=lambda item: (item[0], item[1]))
            _, _, selected, effective = candidates[0]
            expires_at = resolved_now + timedelta(seconds=self._policy.lease_seconds)
            updated = replace(
                selected,
                state=JobState.RUNNING,
                attempts=selected.attempts + 1,
                lease_owner=owner,
                lease_epoch=selected.lease_epoch + 1,
                lease_expires_at=expires_at,
                priority_effective=effective,
                next_attempt_at=None,
                updated_at=resolved_now,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.started", resolved_now)
            lease = JobLease(
                job_id=stored.id,
                owner=owner,
                epoch=stored.lease_epoch,
                expires_at=expires_at,
            )
            return stored, lease

    def renew_lease(
        self,
        lease: JobLease,
        *,
        now: datetime | None = None,
        extend_seconds: float | None = None,
    ) -> JobLease:
        resolved_now = self._now(now)
        seconds = (
            extend_seconds if extend_seconds is not None else self._policy.lease_seconds
        )
        if seconds <= 0:
            raise ValueError("extend_seconds must be positive")
        with self._repo.transaction():
            job = self._require_job(lease.job_id)
            self._require_lease(job, lease, resolved_now)
            expires_at = resolved_now + timedelta(seconds=seconds)
            updated = replace(
                job,
                lease_expires_at=expires_at,
                updated_at=resolved_now,
            )
            self._repo.put(updated)
            return JobLease(
                job_id=updated.id,
                owner=lease.owner,
                epoch=lease.epoch,
                expires_at=expires_at,
            )

    def checkpoint(
        self,
        lease: JobLease,
        *,
        checkpoint_ref: str,
        usage: JobUsage | None = None,
        now: datetime | None = None,
    ) -> Job:
        _require_non_empty(checkpoint_ref, "checkpoint_ref")
        if usage is not None and not isinstance(usage, JobUsage):
            raise ValueError("usage must be a JobUsage")
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(lease.job_id)
            self._require_lease(job, lease, resolved_now)
            updated = replace(
                job,
                checkpoint_ref=checkpoint_ref,
                usage=usage if usage is not None else job.usage,
                updated_at=resolved_now,
            )
            if updated.budget is not None and budget_exhausted(
                updated.budget, updated.usage
            ):
                updated = replace(
                    updated,
                    state=JobState.PAUSED,
                    lease_owner=None,
                    lease_expires_at=None,
                    paused_reason="budget",
                    updated_at=resolved_now,
                )
                stored = self._repo.put(updated)
                self._emit(stored, "job.paused", resolved_now)
                return stored
            return self._repo.put(updated)

    def complete(
        self,
        lease: JobLease,
        *,
        usage: JobUsage | None = None,
        checkpoint_ref: str | None = None,
        result_ref: str | None = None,
        now: datetime | None = None,
    ) -> Job:
        if usage is not None and not isinstance(usage, JobUsage):
            raise ValueError("usage must be a JobUsage")
        if checkpoint_ref is not None:
            _require_non_empty(checkpoint_ref, "checkpoint_ref")
        if result_ref is not None:
            _require_non_empty(result_ref, "result_ref")
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(lease.job_id)
            self._require_lease(job, lease, resolved_now)
            updated = replace(
                job,
                state=JobState.SUCCEEDED,
                usage=usage if usage is not None else job.usage,
                checkpoint_ref=(
                    checkpoint_ref if checkpoint_ref is not None else job.checkpoint_ref
                ),
                result_ref=(result_ref if result_ref is not None else job.result_ref),
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=None,
                updated_at=resolved_now,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.succeeded", resolved_now)
            return stored

    def fail(
        self,
        lease: JobLease,
        *,
        error_code: str,
        retryable: bool = True,
        usage: JobUsage | None = None,
        now: datetime | None = None,
    ) -> Job:
        _require_non_empty(error_code, "error_code")
        if usage is not None and not isinstance(usage, JobUsage):
            raise ValueError("usage must be a JobUsage")
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(lease.job_id)
            self._require_lease(job, lease, resolved_now)
            base = replace(
                job,
                usage=usage if usage is not None else job.usage,
                last_error_code=error_code,
                updated_at=resolved_now,
            )
            if not retryable:
                updated = replace(
                    base,
                    state=JobState.FAILED,
                    lease_owner=None,
                    lease_expires_at=None,
                    next_attempt_at=None,
                )
                stored = self._repo.put(updated)
                self._emit(stored, "job.failed", resolved_now)
                return stored
            if job.attempts >= self._policy.retry.max_attempts:
                updated = replace(
                    base,
                    state=JobState.DEAD_LETTER,
                    lease_owner=None,
                    lease_expires_at=None,
                    next_attempt_at=None,
                )
                stored = self._repo.put(updated)
                self._emit(stored, "job.dead_letter", resolved_now)
                return stored
            next_attempt_at = retry_due_at(
                resolved_now,
                job.attempts,
                self._policy.retry,
                rng=self._rng,
            )
            updated = replace(
                base,
                state=JobState.RETRY_WAIT,
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=next_attempt_at,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.retry_wait", resolved_now)
            return stored

    def yield_job(
        self,
        lease: JobLease,
        *,
        checkpoint_ref: str | None = None,
        usage: JobUsage | None = None,
        now: datetime | None = None,
    ) -> Job:
        """Preempt a running job back to queued without counting a failure."""
        if usage is not None and not isinstance(usage, JobUsage):
            raise ValueError("usage must be a JobUsage")
        if checkpoint_ref is not None:
            _require_non_empty(checkpoint_ref, "checkpoint_ref")
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(lease.job_id)
            self._require_lease(job, lease, resolved_now)
            updated = replace(
                job,
                state=JobState.QUEUED,
                attempts=max(0, job.attempts - 1),
                usage=usage if usage is not None else job.usage,
                checkpoint_ref=(
                    checkpoint_ref if checkpoint_ref is not None else job.checkpoint_ref
                ),
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=None,
                priority_effective=job.priority_base,
                updated_at=resolved_now,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.yielded", resolved_now)
            return stored

    def pause_queued(
        self,
        owner_id: object,
        job_id: str,
        *,
        expected_version: int | None = None,
        now: datetime | None = None,
    ) -> Job:
        """Pause a queued/retry-wait job with an outbox event.

        The repository instance is already owner-scoped, so `owner_id` is
        accepted for caller symmetry with the operator API and not persisted.
        """
        del owner_id
        _require_non_empty(job_id, "job_id")
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(job_id)
            if expected_version is not None and job_version(job) != expected_version:
                raise JobConflict("job version conflict")
            if job.state is JobState.RUNNING:
                raise JobConflict("running job cannot be paused")
            if job.state is JobState.PAUSED:
                return job
            if job.state not in {JobState.QUEUED, JobState.RETRY_WAIT}:
                raise JobConflict(
                    f"job {job_id} cannot be paused from {job.state.value}"
                )
            updated = replace(
                job,
                state=JobState.PAUSED,
                paused_reason="operator",
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=None,
                updated_at=resolved_now,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.paused", resolved_now)
            return stored

    def resume(
        self,
        job_id: str,
        *,
        budget: JobBudget | None = None,
        now: datetime | None = None,
    ) -> Job:
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(job_id)
            if job.state is not JobState.PAUSED:
                raise JobUnavailable(f"job {job_id} is not paused")
            if budget is None or not isinstance(budget, JobBudget):
                raise JobConflict("resume requires a new job budget")
            if budget_exhausted(budget, job.usage):
                raise JobConflict("new budget must exceed recorded usage")
            updated = replace(
                job,
                state=JobState.QUEUED,
                budget=budget,
                paused_reason=None,
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=None,
                priority_effective=job.priority_base,
                updated_at=resolved_now,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.resumed", resolved_now)
            return stored

    def request_cancel(
        self,
        job_id: str,
        *,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> Job:
        if reason is not None:
            _require_non_empty(reason, "reason")
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(job_id)
            if job.state.is_terminal:
                raise JobConflict(
                    f"job {job_id} is already terminal: {job.state.value}"
                )
            if job.state is JobState.CANCEL_PENDING:
                return job
            cancel_reason = reason if reason is not None else job.cancel_reason
            if job.state is JobState.RUNNING:
                updated = replace(
                    job,
                    state=JobState.CANCEL_PENDING,
                    cancel_reason=cancel_reason,
                    updated_at=resolved_now,
                )
                stored = self._repo.put(updated)
                self._emit(stored, "job.cancel_pending", resolved_now)
                return stored
            if job.state in {
                JobState.QUEUED,
                JobState.RETRY_WAIT,
                JobState.PAUSED,
            }:
                updated = replace(
                    job,
                    state=JobState.CANCELLED,
                    cancel_reason=cancel_reason,
                    lease_owner=None,
                    lease_expires_at=None,
                    next_attempt_at=None,
                    paused_reason=None,
                    updated_at=resolved_now,
                )
                stored = self._repo.put(updated)
                self._emit(stored, "job.cancelled", resolved_now)
                return stored
            raise JobConflict(
                f"job {job_id} cannot be cancelled from {job.state.value}"
            )

    def confirm_cancelled(self, lease: JobLease, *, now: datetime | None = None) -> Job:
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(lease.job_id)
            if job.state is not JobState.CANCEL_PENDING:
                raise JobUnavailable(f"job {job.id} is not cancel_pending")
            self._require_lease(job, lease, resolved_now, state=JobState.CANCEL_PENDING)
            updated = replace(
                job,
                state=JobState.CANCELLED,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=resolved_now,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.cancelled", resolved_now)
            return stored

    def release_cancel_pending(
        self, job_id: str, *, now: datetime | None = None
    ) -> Job:
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(job_id)
            if job.state is not JobState.CANCEL_PENDING:
                raise JobUnavailable(f"job {job_id} is not cancel_pending")
            updated = replace(
                job,
                state=JobState.CANCELLED,
                lease_owner=None,
                lease_expires_at=None,
                updated_at=resolved_now,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.cancelled", resolved_now)
            return stored

    def retry_dead_letter(self, job_id: str, *, now: datetime | None = None) -> Job:
        resolved_now = self._now(now)
        with self._repo.transaction():
            job = self._require_job(job_id)
            if job.state is not JobState.DEAD_LETTER:
                raise JobUnavailable(f"job {job_id} is not dead_letter")
            updated = replace(
                job,
                state=JobState.QUEUED,
                attempts=0,
                lease_owner=None,
                lease_expires_at=None,
                next_attempt_at=None,
                last_error_code=None,
                paused_reason=None,
                cancel_reason=None,
                priority_effective=job.priority_base,
                updated_at=resolved_now,
            )
            stored = self._repo.put(updated)
            self._emit(stored, "job.requeued", resolved_now)
            return stored

    def consume_event(self, key: InboxKey) -> bool:
        if not isinstance(key, InboxKey):
            raise TypeError("key must be an InboxKey")
        with self._repo.transaction():
            return self._repo.consume_inbox(key)

    def recover_expired(
        self,
        *,
        now: datetime | None = None,
        blocked_request_ids: Collection[str] = (),
    ) -> ReconcileReport:
        resolved_now = self._now(now)
        blocked = frozenset(blocked_request_ids)
        retried: list[str] = []
        dead_lettered: list[str] = []
        cancel_pending: list[str] = []
        with self._repo.transaction():
            for listed in self._repo.list_jobs(states=(JobState.RUNNING,)):
                if (
                    listed.lease_expires_at is None
                    or listed.lease_expires_at > resolved_now
                ):
                    continue
                job = self._require_job(listed.id)
                if job.state is not JobState.RUNNING:
                    continue
                if job.lease_expires_at is None or job.lease_expires_at > resolved_now:
                    continue
                if job.request_id is not None and job.request_id in blocked:
                    updated = replace(
                        job,
                        state=JobState.CANCEL_PENDING,
                        updated_at=resolved_now,
                    )
                    stored = self._repo.put(updated)
                    self._emit(stored, "job.cancel_pending", resolved_now)
                    cancel_pending.append(job.id)
                    continue
                if job.attempts >= self._policy.retry.max_attempts:
                    updated = replace(
                        job,
                        state=JobState.DEAD_LETTER,
                        lease_owner=None,
                        lease_expires_at=None,
                        next_attempt_at=None,
                        updated_at=resolved_now,
                    )
                    stored = self._repo.put(updated)
                    self._emit(stored, "job.dead_letter", resolved_now)
                    dead_lettered.append(job.id)
                    continue
                next_attempt_at = retry_due_at(
                    resolved_now,
                    job.attempts,
                    self._policy.retry,
                    rng=self._rng,
                )
                updated = replace(
                    job,
                    state=JobState.RETRY_WAIT,
                    lease_owner=None,
                    lease_expires_at=None,
                    next_attempt_at=next_attempt_at,
                    updated_at=resolved_now,
                )
                stored = self._repo.put(updated)
                self._emit(stored, "job.retry_wait", resolved_now)
                retried.append(job.id)
        return ReconcileReport(
            retried=tuple(retried),
            dead_lettered=tuple(dead_lettered),
            cancel_pending=tuple(cancel_pending),
        )

    def counts(self) -> dict[JobState, int]:
        with self._repo.transaction():
            return self._repo.counts()

    def outbox(self) -> tuple[InMemoryOutboxEvent, ...]:
        with self._repo.transaction():
            return self._repo.outbox()

    def get(self, job_id: str) -> Job:
        with self._repo.transaction():
            return self._require_job(job_id)
