import dataclasses
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from pda_scheduler import (
    AgentRunStart,
    AgentRunStatus,
    InboxKey,
    InMemoryJobRepository,
    InMemoryOutboxEvent,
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
    PriorityJobScheduler,
    ReconcileReport,
    RetryPolicy,
    SchedulerPolicy,
    budget_exhausted,
    effective_priority,
    job_version,
    retry_due_at,
)

T0 = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> datetime:
        self.now += timedelta(**kwargs)
        return self.now


def make_scheduler(
    *,
    clock: FakeClock | None = None,
    retry: RetryPolicy | None = None,
    lease_seconds: float = 30.0,
    aging_interval_seconds: float = 60.0,
    aging_max_steps: int = 2,
    rng=lambda: 0.0,
) -> tuple[PriorityJobScheduler, FakeClock]:
    actual_clock = clock or FakeClock()
    policy = SchedulerPolicy(
        retry=retry
        or RetryPolicy(
            max_attempts=2,
            base_delay_ms=1000,
            max_delay_ms=10_000,
            jitter_ratio=0.0,
        ),
        lease_seconds=lease_seconds,
        aging_interval_seconds=aging_interval_seconds,
        aging_max_steps=aging_max_steps,
    )
    return (
        PriorityJobScheduler(policy=policy, clock=actual_clock, rng=rng),
        actual_clock,
    )


def claim_one(scheduler: PriorityJobScheduler, owner: str = "worker-1") -> tuple:
    claimed = scheduler.claim(owner)
    assert claimed is not None
    return claimed


def test_state_transitions_and_counts_cover_all_states() -> None:
    scheduler, clock = make_scheduler()

    scheduler.enqueue(
        NewJob(
            kind="queued",
            idempotency_key="queued",
            priority=Priority.P6,
        )
    )

    running_new = scheduler.enqueue(
        NewJob(kind="running", idempotency_key="running", priority=Priority.P5)
    )
    _, running_lease = claim_one(scheduler)
    assert scheduler.get(running_new.job.id).state is JobState.RUNNING

    paused_new = scheduler.enqueue(
        NewJob(
            kind="paused",
            idempotency_key="paused",
            priority=Priority.P4,
            budget=JobBudget(max_tokens=10),
        )
    )
    _, paused_lease = claim_one(scheduler)
    paused = scheduler.checkpoint(
        paused_lease,
        checkpoint_ref="cp-paused",
        usage=JobUsage(tokens=10),
    )
    assert paused.id == paused_new.job.id
    assert paused.state is JobState.PAUSED

    retry_new = scheduler.enqueue(
        NewJob(kind="retry", idempotency_key="retry", priority=Priority.P3)
    )
    _, retry_lease = claim_one(scheduler)
    retried = scheduler.fail(retry_lease, error_code="E_TEMP", retryable=True)
    assert retried.id == retry_new.job.id
    assert retried.state is JobState.RETRY_WAIT

    cancel_pending_new = scheduler.enqueue(
        NewJob(
            kind="cancel_pending",
            idempotency_key="cancel_pending",
            priority=Priority.P2,
        )
    )
    _, cancel_lease = claim_one(scheduler)
    cancel_pending = scheduler.request_cancel(cancel_pending_new.job.id, reason="user")
    assert cancel_pending.state is JobState.CANCEL_PENDING

    cancelled_new = scheduler.enqueue(
        NewJob(kind="cancelled", idempotency_key="cancelled", priority=Priority.P2)
    )
    cancelled = scheduler.request_cancel(cancelled_new.job.id)
    assert cancelled.state is JobState.CANCELLED

    succeeded_new = scheduler.enqueue(
        NewJob(kind="succeeded", idempotency_key="succeeded", priority=Priority.P1)
    )
    _, succeeded_lease = claim_one(scheduler)
    succeeded = scheduler.complete(succeeded_lease, usage=JobUsage(tokens=5))
    assert succeeded.id == succeeded_new.job.id
    assert succeeded.state is JobState.SUCCEEDED

    failed_new = scheduler.enqueue(
        NewJob(kind="failed", idempotency_key="failed", priority=Priority.P0)
    )
    _, failed_lease = claim_one(scheduler)
    failed = scheduler.fail(failed_lease, error_code="E_PERMANENT", retryable=False)
    assert failed.id == failed_new.job.id
    assert failed.state is JobState.FAILED

    dead_new = scheduler.enqueue(
        NewJob(kind="dead", idempotency_key="dead", priority=Priority.P0)
    )
    _, dead_lease = claim_one(scheduler)
    first_failure = scheduler.fail(dead_lease, error_code="E_TEMP", retryable=True)
    assert first_failure.state is JobState.RETRY_WAIT
    clock.advance(seconds=2)
    _, dead_lease_2 = claim_one(scheduler)
    dead = scheduler.fail(dead_lease_2, error_code="E_TEMP", retryable=True)
    assert dead.id == dead_new.job.id
    assert dead.state is JobState.DEAD_LETTER

    counts = scheduler.counts()
    assert set(counts) == set(JobState)
    assert len(counts) == 9
    for state in JobState:
        assert counts[state] == 1, state
    assert running_lease.epoch == 1
    assert cancel_lease.epoch == 1
    assert paused_lease.epoch == 1


def test_priority_mapping_enqueue_idempotency_outbox_and_inbox() -> None:
    scheduler, _ = make_scheduler()
    assert [priority.value for priority in Priority] == [
        "P0",
        "P1",
        "P2",
        "P3",
        "P4",
        "P5",
        "P6",
    ]
    assert [priority.rank for priority in Priority] == list(range(7))

    payload = {
        "text": "raw user text TOP_SECRET",
        "password": "hunter2-secret",
    }
    request = NewJob(
        kind="chat",
        idempotency_key="chat-1",
        priority=Priority.P1,
        payload=payload,
    )
    first = scheduler.enqueue(request)
    assert first.created is True
    assert first.job.state is JobState.QUEUED
    assert first.job.priority_base is Priority.P1
    assert first.job.priority_effective is Priority.P1
    assert first.job.attempts == 0
    assert first.job.lease_epoch == 0

    duplicate = scheduler.enqueue(
        NewJob(
            kind="chat",
            idempotency_key="chat-1",
            priority=Priority.P1,
            payload=dict(payload),
        )
    )
    assert duplicate.created is False
    assert duplicate.job.id == first.job.id

    with pytest.raises(JobConflict):
        scheduler.enqueue(
            NewJob(
                kind="chat",
                idempotency_key="chat-1",
                priority=Priority.P1,
                payload={"text": "different"},
            )
        )

    def enqueue_same(_: int) -> tuple[str, bool]:
        result = scheduler.enqueue(
            NewJob(
                kind="chat",
                idempotency_key="chat-1",
                priority=Priority.P1,
                payload=dict(payload),
            )
        )
        return result.job.id, result.created

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(enqueue_same, range(16)))
    assert {job_id for job_id, _ in results} == {first.job.id}
    assert sum(1 for _, created in results if created) == 0

    events = scheduler.outbox()
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, InMemoryOutboxEvent)
    assert event.topic == "job.enqueued"
    assert event.schema_version == 1
    assert event.event_id
    assert event.created_at == T0
    serialized = json.dumps(event.payload, sort_keys=True)
    assert "TOP_SECRET" not in serialized
    assert "raw user text" not in serialized
    assert "hunter2-secret" not in serialized
    assert first.job.id in serialized

    inbox = InboxKey(consumer="memory", event_id="evt-1")
    assert scheduler.consume_event(inbox) is True
    assert scheduler.consume_event(inbox) is False

    concurrent_key = InboxKey(consumer="memory", event_id="evt-concurrent")

    def consume(_: int) -> bool:
        return scheduler.consume_event(concurrent_key)

    with ThreadPoolExecutor(max_workers=8) as pool:
        consumed = list(pool.map(consume, range(16)))
    assert consumed.count(True) == 1


def test_parent_priority_inheritance_without_permissions() -> None:
    scheduler, _ = make_scheduler()
    parent = scheduler.enqueue(
        NewJob(kind="chat", idempotency_key="parent", priority=Priority.P2)
    ).job

    inherited = scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key="child-inherit",
            parent_job_id=parent.id,
        )
    ).job
    assert inherited.parent_job_id == parent.id
    assert inherited.priority_base is Priority.P2
    assert inherited.priority_effective is Priority.P2

    same = scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key="child-same",
            parent_job_id=parent.id,
            priority=Priority.P2,
        )
    ).job
    assert same.priority_base is Priority.P2

    with pytest.raises(JobConflict):
        scheduler.enqueue(
            NewJob(
                kind="research",
                idempotency_key="child-conflict",
                parent_job_id=parent.id,
                priority=Priority.P1,
            )
        )
    with pytest.raises(JobMissing):
        scheduler.enqueue(
            NewJob(
                kind="research",
                idempotency_key="child-missing",
                parent_job_id="missing-parent",
            )
        )

    job_fields = {field.name for field in dataclasses.fields(type(parent))}
    new_job_fields = {field.name for field in dataclasses.fields(NewJob)}
    forbidden = {"permissions", "allowed_tools", "tool_scopes"}
    assert not (job_fields & forbidden)
    assert not (new_job_fields & forbidden)


def test_bounded_aging_promotes_but_never_above_p1() -> None:
    policy = SchedulerPolicy(
        retry=RetryPolicy(),
        aging_interval_seconds=60.0,
        aging_max_steps=2,
    )
    assert effective_priority(Priority.P5, 0.0, policy) is Priority.P5
    assert effective_priority(Priority.P5, 60.0, policy) is Priority.P4
    assert effective_priority(Priority.P5, 120.0, policy) is Priority.P3
    assert effective_priority(Priority.P5, 100_000.0, policy) is Priority.P3
    assert effective_priority(Priority.P2, 100_000.0, policy) is Priority.P1
    assert effective_priority(Priority.P1, 100_000.0, policy) is Priority.P1
    assert effective_priority(Priority.P0, 100_000.0, policy) is Priority.P0

    wide = SchedulerPolicy(
        retry=RetryPolicy(),
        aging_interval_seconds=60.0,
        aging_max_steps=10,
    )
    assert effective_priority(Priority.P5, 100_000.0, wide) is Priority.P1

    scheduler, clock = make_scheduler(aging_interval_seconds=60.0)
    low = scheduler.enqueue(
        NewJob(kind="research", idempotency_key="low", priority=Priority.P5)
    ).job
    clock.advance(seconds=120)
    scheduler.enqueue(
        NewJob(kind="secretary", idempotency_key="high", priority=Priority.P4)
    )
    claimed, _ = claim_one(scheduler)
    assert claimed.id == low.id
    assert claimed.priority_effective is Priority.P3

    scheduler2, clock2 = make_scheduler(aging_interval_seconds=60.0, aging_max_steps=10)
    old = scheduler2.enqueue(
        NewJob(kind="research", idempotency_key="old", priority=Priority.P5)
    ).job
    clock2.advance(seconds=10_000)
    claimed2, _ = claim_one(scheduler2)
    assert claimed2.id == old.id
    assert claimed2.priority_effective is Priority.P1


def test_claim_fifo_lease_epoch_attempts_and_fencing() -> None:
    scheduler, clock = make_scheduler(lease_seconds=30.0)
    job_a = scheduler.enqueue(
        NewJob(kind="a", idempotency_key="a", priority=Priority.P1)
    ).job
    job_b = scheduler.enqueue(
        NewJob(kind="b", idempotency_key="b", priority=Priority.P1)
    ).job
    job_c = scheduler.enqueue(
        NewJob(kind="c", idempotency_key="c", priority=Priority.P0)
    ).job

    claimed_c, lease_c = claim_one(scheduler, "worker-1")
    assert claimed_c.id == job_c.id
    assert claimed_c.attempts == 1
    assert claimed_c.lease_epoch == 1
    assert lease_c.owner == "worker-1"
    assert lease_c.epoch == 1
    assert lease_c.expires_at == T0 + timedelta(seconds=30)

    claimed_a, lease_a = claim_one(scheduler, "worker-1")
    claimed_b, _ = claim_one(scheduler, "worker-2")
    assert claimed_a.id == job_a.id
    assert claimed_b.id == job_b.id
    assert scheduler.claim("worker-3") is None

    clock.advance(seconds=10)
    renewed = scheduler.renew_lease(lease_a)
    assert renewed.epoch == lease_a.epoch
    assert renewed.expires_at == clock.now + timedelta(seconds=30)
    assert scheduler.get(job_a.id).lease_expires_at == renewed.expires_at

    with pytest.raises(LeaseLost):
        scheduler.renew_lease(JobLease(job_id=job_a.id, owner="worker-1", epoch=0))
    with pytest.raises(LeaseLost):
        scheduler.renew_lease(
            JobLease(job_id=job_a.id, owner="other", epoch=lease_a.epoch)
        )
    with pytest.raises(LeaseLost):
        scheduler.checkpoint(
            JobLease(job_id=job_a.id, owner="worker-1", epoch=0),
            checkpoint_ref="stale",
        )

    failed = scheduler.fail(lease_a, error_code="E_TEMP", retryable=True)
    assert failed.state is JobState.RETRY_WAIT
    clock.advance(seconds=5)
    reclaimed, new_lease = claim_one(scheduler, "worker-2")
    assert reclaimed.id == job_a.id
    assert reclaimed.attempts == 2
    assert reclaimed.lease_epoch == 2
    assert new_lease.epoch == 2

    with pytest.raises(LeaseLost):
        scheduler.complete(lease_a)
    with pytest.raises(LeaseLost):
        scheduler.renew_lease(lease_a)

    clock.advance(seconds=31)
    with pytest.raises(LeaseLost):
        scheduler.renew_lease(new_lease)


def test_retry_backoff_jitter_and_terminal_failures() -> None:
    retry = RetryPolicy(
        max_attempts=3,
        base_delay_ms=1000,
        max_delay_ms=5000,
        jitter_ratio=0.5,
    )
    assert retry_due_at(T0, 1, retry, rng=lambda: 0.0) == T0 + timedelta(
        milliseconds=1000
    )
    assert retry_due_at(T0, 2, retry, rng=lambda: 0.0) == T0 + timedelta(
        milliseconds=2000
    )
    assert retry_due_at(T0, 3, retry, rng=lambda: 0.0) == T0 + timedelta(
        milliseconds=4000
    )
    assert retry_due_at(T0, 4, retry, rng=lambda: 0.0) == T0 + timedelta(
        milliseconds=5000
    )
    assert retry_due_at(T0, 4, retry, rng=lambda: 1.0) == T0 + timedelta(
        milliseconds=5000
    )
    assert retry_due_at(T0, 1, retry, rng=lambda: 1.0) == T0 + timedelta(
        milliseconds=1500
    )

    scheduler, clock = make_scheduler(retry=retry, rng=lambda: 1.0)
    job = scheduler.enqueue(
        NewJob(kind="chat", idempotency_key="retry-job", priority=Priority.P2)
    ).job
    _, lease = claim_one(scheduler)
    first = scheduler.fail(lease, error_code="E_TEMP", retryable=True)
    assert first.state is JobState.RETRY_WAIT
    assert first.next_attempt_at == clock.now + timedelta(milliseconds=1500)
    assert first.last_error_code == "E_TEMP"

    clock.advance(milliseconds=1000)
    assert scheduler.claim("worker-1") is None
    clock.advance(milliseconds=600)
    _, lease2 = claim_one(scheduler)
    second = scheduler.fail(lease2, error_code="E_TEMP", retryable=True)
    assert second.attempts == 2
    assert second.next_attempt_at == clock.now + timedelta(milliseconds=3000)

    clock.advance(milliseconds=3100)
    _, lease3 = claim_one(scheduler)
    third = scheduler.fail(lease3, error_code="E_TEMP", retryable=True)
    assert third.id == job.id
    assert third.attempts == 3
    assert third.state is JobState.DEAD_LETTER

    non_retry = scheduler.enqueue(
        NewJob(kind="mail", idempotency_key="non-retry", priority=Priority.P2)
    ).job
    _, non_retry_lease = claim_one(scheduler)
    terminal = scheduler.fail(
        non_retry_lease, error_code="E_PERMANENT", retryable=False
    )
    assert terminal.id == non_retry.id
    assert terminal.state is JobState.FAILED
    assert scheduler.claim("worker-1") is None
    with pytest.raises(JobConflict):
        scheduler.request_cancel(non_retry.id)


def test_budget_exhaustion_pauses_and_resume_requires_new_budget() -> None:
    assert budget_exhausted(None, JobUsage(tokens=10**9)) is False
    assert budget_exhausted(JobBudget(max_tokens=10), JobUsage(tokens=9)) is False
    assert budget_exhausted(JobBudget(max_tokens=10), JobUsage(tokens=10)) is True
    assert budget_exhausted(JobBudget(max_time_ms=100), JobUsage(time_ms=100)) is True
    assert (
        budget_exhausted(JobBudget(max_cost_micros=50), JobUsage(cost_micros=51))
        is True
    )
    assert budget_exhausted(JobBudget(max_calls=2), JobUsage(calls=2)) is True
    with pytest.raises(ValueError):
        JobBudget()
    with pytest.raises(ValueError):
        JobUsage(tokens=-1)

    scheduler, _ = make_scheduler()
    job = scheduler.enqueue(
        NewJob(
            kind="chat",
            idempotency_key="budget",
            priority=Priority.P1,
            budget=JobBudget(
                max_tokens=100,
                max_time_ms=1000,
                max_cost_micros=1000,
                max_calls=5,
            ),
        )
    ).job
    _, lease = claim_one(scheduler)

    running = scheduler.checkpoint(
        lease,
        checkpoint_ref="cp-1",
        usage=JobUsage(tokens=40, time_ms=100, cost_micros=10, calls=1),
    )
    assert running.state is JobState.RUNNING
    assert running.checkpoint_ref == "cp-1"
    assert running.usage == JobUsage(tokens=40, time_ms=100, cost_micros=10, calls=1)

    paused = scheduler.checkpoint(
        lease,
        checkpoint_ref="cp-2",
        usage=JobUsage(tokens=100, time_ms=100, cost_micros=10, calls=1),
    )
    assert paused.state is JobState.PAUSED
    assert paused.checkpoint_ref == "cp-2"
    assert paused.paused_reason == "budget"
    assert paused.usage.tokens == 100
    assert paused.lease_owner is None
    assert paused.lease_expires_at is None
    with pytest.raises(LeaseLost):
        scheduler.complete(lease)

    with pytest.raises(JobConflict):
        scheduler.resume(job.id)
    with pytest.raises(JobConflict):
        scheduler.resume(job.id, budget=JobBudget(max_tokens=50))
    resumed = scheduler.resume(job.id, budget=JobBudget(max_tokens=200))
    assert resumed.state is JobState.QUEUED
    assert resumed.budget == JobBudget(max_tokens=200)
    assert resumed.usage.tokens == 100
    assert resumed.paused_reason is None
    assert resumed.checkpoint_ref == "cp-2"

    reclaimed, new_lease = claim_one(scheduler)
    assert reclaimed.id == job.id
    assert reclaimed.attempts == 2
    assert reclaimed.lease_epoch == 2
    assert new_lease.epoch == 2

    other = scheduler.enqueue(
        NewJob(kind="chat", idempotency_key="not-paused", priority=Priority.P2)
    ).job
    with pytest.raises(JobUnavailable):
        scheduler.resume(other.id, budget=JobBudget(max_calls=1))


def test_cancellation_paths_and_release_rules() -> None:
    scheduler, _ = make_scheduler()

    queued = scheduler.enqueue(
        NewJob(kind="a", idempotency_key="queued-cancel", priority=Priority.P2)
    ).job
    cancelled = scheduler.request_cancel(queued.id, reason="user")
    assert cancelled.state is JobState.CANCELLED
    assert cancelled.cancel_reason == "user"
    assert cancelled.lease_owner is None

    retry_job = scheduler.enqueue(
        NewJob(kind="b", idempotency_key="retry-cancel", priority=Priority.P1)
    ).job
    _, retry_lease = claim_one(scheduler)
    scheduler.fail(retry_lease, error_code="E_TEMP", retryable=True)
    assert scheduler.request_cancel(retry_job.id).state is JobState.CANCELLED

    paused_job = scheduler.enqueue(
        NewJob(
            kind="c",
            idempotency_key="paused-cancel",
            priority=Priority.P1,
            budget=JobBudget(max_tokens=1),
        )
    ).job
    _, paused_lease = claim_one(scheduler)
    scheduler.checkpoint(paused_lease, checkpoint_ref="cp", usage=JobUsage(tokens=1))
    assert scheduler.request_cancel(paused_job.id).state is JobState.CANCELLED

    running = scheduler.enqueue(
        NewJob(kind="d", idempotency_key="running-cancel", priority=Priority.P1)
    ).job
    _, lease = claim_one(scheduler)
    pending = scheduler.request_cancel(running.id, reason="stop")
    assert pending.state is JobState.CANCEL_PENDING
    assert pending.lease_owner == lease.owner
    assert pending.cancel_reason == "stop"
    assert scheduler.request_cancel(running.id).state is JobState.CANCEL_PENDING
    with pytest.raises(LeaseLost):
        scheduler.confirm_cancelled(
            JobLease(job_id=running.id, owner=lease.owner, epoch=lease.epoch - 1)
        )
    confirmed = scheduler.confirm_cancelled(lease)
    assert confirmed.state is JobState.CANCELLED
    assert confirmed.lease_owner is None

    with pytest.raises(JobUnavailable):
        scheduler.confirm_cancelled(lease)

    release_job = scheduler.enqueue(
        NewJob(kind="e", idempotency_key="release-cancel", priority=Priority.P1)
    ).job
    claim_one(scheduler)
    scheduler.request_cancel(release_job.id)
    released = scheduler.release_cancel_pending(release_job.id)
    assert released.state is JobState.CANCELLED
    assert released.lease_owner is None
    with pytest.raises(JobUnavailable):
        scheduler.release_cancel_pending(release_job.id)

    with pytest.raises(JobUnavailable):
        scheduler.confirm_cancelled(
            JobLease(job_id=queued.id, owner="worker-1", epoch=1)
        )
    with pytest.raises(JobMissing):
        scheduler.request_cancel("missing-job")
    with pytest.raises(JobConflict):
        scheduler.request_cancel(cancelled.id)


def test_retry_dead_letter_resets_attempts_and_keeps_job_id() -> None:
    scheduler, _ = make_scheduler(
        retry=RetryPolicy(
            max_attempts=1,
            base_delay_ms=100,
            max_delay_ms=1000,
            jitter_ratio=0.0,
        )
    )
    job = scheduler.enqueue(
        NewJob(kind="dead", idempotency_key="dead-retry", priority=Priority.P2)
    ).job
    _, lease = claim_one(scheduler)
    dead = scheduler.fail(lease, error_code="E_TEMP", retryable=True)
    assert dead.state is JobState.DEAD_LETTER
    assert dead.attempts == 1

    requeued = scheduler.retry_dead_letter(job.id)
    assert requeued.id == job.id
    assert requeued.state is JobState.QUEUED
    assert requeued.attempts == 0
    assert requeued.last_error_code is None
    assert requeued.lease_owner is None

    reclaimed, new_lease = claim_one(scheduler)
    assert reclaimed.id == job.id
    assert reclaimed.attempts == 1
    assert reclaimed.lease_epoch == 2
    assert new_lease.epoch == 2

    other = scheduler.enqueue(
        NewJob(kind="ok", idempotency_key="not-dead", priority=Priority.P2)
    ).job
    with pytest.raises(JobUnavailable):
        scheduler.retry_dead_letter(other.id)


def test_recover_expired_blocked_request_and_idle() -> None:
    scheduler, clock = make_scheduler(
        lease_seconds=10.0,
        retry=RetryPolicy(
            max_attempts=2,
            base_delay_ms=1000,
            max_delay_ms=1000,
            jitter_ratio=0.0,
        ),
    )

    blocked = scheduler.enqueue(
        NewJob(
            kind="tool",
            idempotency_key="blocked",
            priority=Priority.P1,
            request_id="req-unknown",
        )
    ).job
    _, blocked_lease = claim_one(scheduler, "worker-blocked")

    idle = scheduler.enqueue(
        NewJob(
            kind="chat",
            idempotency_key="idle",
            priority=Priority.P5,
            request_id="req-idle",
        )
    ).job
    _, idle_lease = claim_one(scheduler, "worker-idle")

    dead_candidate = scheduler.enqueue(
        NewJob(
            kind="background",
            idempotency_key="expire-dead",
            priority=Priority.P0,
        )
    ).job
    claim_one(scheduler, "worker-dead")

    clock.advance(seconds=20)
    report = scheduler.recover_expired(blocked_request_ids={"req-unknown"})
    assert isinstance(report, ReconcileReport)
    assert blocked.id in report.cancel_pending
    assert idle.id in report.retried
    assert dead_candidate.id in report.retried

    blocked_after = scheduler.get(blocked.id)
    assert blocked_after.state is JobState.CANCEL_PENDING
    assert blocked_after.attempts == 1
    assert blocked_after.lease_epoch == blocked_lease.epoch
    assert blocked_after.lease_owner == "worker-blocked"

    idle_after = scheduler.get(idle.id)
    assert idle_after.state is JobState.RETRY_WAIT
    assert idle_after.lease_owner is None
    assert idle_after.next_attempt_at == clock.now + timedelta(milliseconds=1000)
    assert idle_after.lease_epoch == idle_lease.epoch

    dead_after_first = scheduler.get(dead_candidate.id)
    assert dead_after_first.state is JobState.RETRY_WAIT
    assert dead_after_first.lease_owner is None

    clock.advance(seconds=2)
    reclaimed, second_lease = claim_one(scheduler, "worker-dead-2")
    assert reclaimed.id == dead_candidate.id
    assert reclaimed.attempts == 2
    assert second_lease.epoch == 2

    clock.advance(seconds=20)
    report2 = scheduler.recover_expired(blocked_request_ids={"req-unknown"})
    assert dead_candidate.id in report2.dead_lettered
    dead_final = scheduler.get(dead_candidate.id)
    assert dead_final.state is JobState.DEAD_LETTER
    assert dead_final.lease_owner is None

    blocked_still = scheduler.get(blocked.id)
    assert blocked_still.state is JobState.CANCEL_PENDING
    assert blocked_still.attempts == 1
    assert blocked_still.lease_epoch == blocked_lease.epoch


def test_agent_run_models_and_missing_jobs() -> None:
    run = AgentRunStart(
        trace_id="trace-1",
        job_id="job-1",
        role="research",
        prompt_version=1,
        prompt_sha256="a" * 64,
        input_refs=("memory-1",),
    )
    assert run.status is AgentRunStatus.STARTED
    with pytest.raises(ValueError):
        AgentRunStart(
            trace_id="",
            job_id="job-1",
            role="research",
            prompt_version=1,
            prompt_sha256="a" * 64,
        )
    with pytest.raises(ValueError):
        JobLease(job_id="job-1", owner="", epoch=1)

    scheduler, _ = make_scheduler()
    with pytest.raises(JobMissing):
        scheduler.get("missing")
    repository = InMemoryJobRepository()
    assert isinstance(repository, InMemoryJobRepository)
    assert repository.counts()[JobState.QUEUED] == 0


def test_yield_job_requeues_with_checkpoint_usage_and_outbox() -> None:
    scheduler, _clock = make_scheduler(lease_seconds=30.0)
    job = scheduler.enqueue(
        NewJob(kind="research", idempotency_key="yield", priority=Priority.P2)
    ).job
    claimed, lease = claim_one(scheduler)
    assert claimed.id == job.id

    yielded = scheduler.yield_job(
        lease,
        checkpoint_ref="cp-yield",
        usage=JobUsage(tokens=4, calls=1),
        now=T0 + timedelta(seconds=5),
    )
    assert yielded.state is JobState.QUEUED
    assert yielded.lease_owner is None
    assert yielded.lease_expires_at is None
    assert yielded.checkpoint_ref == "cp-yield"
    assert yielded.usage == JobUsage(tokens=4, calls=1)
    assert yielded.attempts == 0
    assert yielded.lease_epoch == 1
    assert scheduler.outbox()[-1].topic == "job.yielded"

    reclaimed, new_lease = claim_one(scheduler, "worker-2")
    assert reclaimed.id == job.id
    assert reclaimed.checkpoint_ref == "cp-yield"
    assert reclaimed.attempts == 1
    assert new_lease.epoch == 2


def test_yield_job_preserves_retry_budget_across_repeated_yields() -> None:
    scheduler, _ = make_scheduler(
        retry=RetryPolicy(
            max_attempts=3,
            base_delay_ms=1000,
            max_delay_ms=10_000,
            jitter_ratio=0.0,
        )
    )
    job = scheduler.enqueue(
        NewJob(kind="research", idempotency_key="yield-budget", priority=Priority.P2)
    ).job

    for expected_epoch in (1, 2):
        claimed, lease = claim_one(scheduler, f"worker-{expected_epoch}")
        assert claimed.id == job.id
        assert claimed.attempts == 1
        yielded = scheduler.yield_job(
            lease,
            checkpoint_ref=f"cp-{expected_epoch}",
            now=T0 + timedelta(seconds=expected_epoch),
        )
        assert yielded.state is JobState.QUEUED
        assert yielded.attempts == 0

    reclaimed, lease = claim_one(scheduler, "worker-3")
    assert reclaimed.id == job.id
    assert reclaimed.attempts == 1
    assert lease.epoch == 3
    retried = scheduler.fail(
        lease,
        error_code="E_TEMP",
        retryable=True,
        now=T0 + timedelta(seconds=3),
    )
    assert retried.state is JobState.RETRY_WAIT
    assert retried.attempts == 1


def test_yield_job_rejects_stale_lease() -> None:
    scheduler, _ = make_scheduler()
    scheduler.enqueue(
        NewJob(kind="research", idempotency_key="yield-stale", priority=Priority.P2)
    )
    _, lease = claim_one(scheduler)
    with pytest.raises(LeaseLost):
        scheduler.yield_job(
            JobLease(job_id=lease.job_id, owner="other", epoch=lease.epoch),
            checkpoint_ref="cp",
        )


def test_pause_queued_records_outbox_and_validates_version() -> None:
    scheduler, _ = make_scheduler()
    job = scheduler.enqueue(
        NewJob(kind="research", idempotency_key="pause-q", priority=Priority.P2)
    ).job
    version = job_version(job)
    with pytest.raises(JobConflict):
        scheduler.pause_queued("owner", job.id, expected_version=version + 1)
    paused = scheduler.pause_queued("owner", job.id, expected_version=version)
    assert paused.state is JobState.PAUSED
    assert paused.paused_reason == "operator"
    assert paused.lease_owner is None
    assert scheduler.outbox()[-1].topic == "job.paused"


def test_claim_and_list_filter_by_kinds() -> None:
    scheduler, _ = make_scheduler()
    chat = scheduler.enqueue(
        NewJob(kind="chat", idempotency_key="kind-chat", priority=Priority.P1)
    ).job
    research = scheduler.enqueue(
        NewJob(kind="research", idempotency_key="kind-research", priority=Priority.P1)
    ).job
    proactive = scheduler.enqueue(
        NewJob(kind="proactive", idempotency_key="kind-proactive", priority=Priority.P1)
    ).job

    repository = scheduler.repository
    assert [job.id for job in repository.list_jobs()] == [
        chat.id,
        research.id,
        proactive.id,
    ]
    assert [job.id for job in repository.list_jobs(kinds=None)] == [
        chat.id,
        research.id,
        proactive.id,
    ]
    assert [
        job.id for job in repository.list_jobs(kinds=("research", "proactive"))
    ] == [research.id, proactive.id]
    assert repository.list_jobs(kinds=()) == []
    assert repository.list_jobs(kinds={"missing"}) == []

    assert scheduler.claim("worker-empty", kinds=()) is None
    first = scheduler.claim("worker-1", kinds=("research",))
    assert first is not None
    assert first[0].id == research.id
    second = scheduler.claim("worker-1", kinds=("proactive",))
    assert second is not None
    assert second[0].id == proactive.id
    assert scheduler.claim("worker-1", kinds=("research", "proactive")) is None
    remaining = scheduler.claim("worker-1")
    assert remaining is not None
    assert remaining[0].id == chat.id
    assert scheduler.claim("worker-1") is None
