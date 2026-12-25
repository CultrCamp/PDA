"""Slot reconciliation tests (issue #30): unknown slots block, idle slots recover."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pda_agent_runtime.llm_slot import LLMSlotStore, SlotState
from pda_scheduler import (
    InMemoryJobRepository,
    JobBudget,
    JobState,
    NewJob,
    Priority,
    PriorityJobScheduler,
    RetryPolicy,
    SchedulerPolicy,
)
from pda_worker.reconciler import SlotReconciler

T0 = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)


class _FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> datetime:
        self.now += timedelta(**kwargs)
        return self.now


def _scheduler(clock: _FakeClock) -> PriorityJobScheduler:
    return PriorityJobScheduler(
        InMemoryJobRepository(),
        policy=SchedulerPolicy(
            retry=RetryPolicy(
                max_attempts=2,
                base_delay_ms=1000,
                max_delay_ms=1000,
                jitter_ratio=0.0,
            ),
            lease_seconds=10.0,
        ),
        clock=clock,
        rng=lambda: 0.0,
    )


class _StaticSlot:
    """Minimal slot store double with inspectable state and release guard."""

    def __init__(self, state: SlotState) -> None:
        self._state = state
        self.operator_release_calls = 0

    def inspect(self) -> SlotState:
        return self._state

    def operator_release(self, *_args: object, **_kwargs: object) -> SlotState:
        self.operator_release_calls += 1
        raise AssertionError("reconciler must never operator_release a slot")


def test_unknown_slot_blocks_expired_job_without_auto_release_or_reclaim(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()
    scheduler = _scheduler(clock)
    request_id = uuid4()
    job = scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key="unknown-slot",
            priority=Priority.P2,
            payload={"query": "synthetic"},
            budget=JobBudget(max_tokens=100),
            request_id=str(request_id),
        )
    ).job
    claimed = scheduler.claim("worker-1")
    assert claimed is not None and claimed[0].id == job.id

    subscription_id = uuid4()
    slot_store = LLMSlotStore.initialize(
        tmp_path / "slot", subscription_id=subscription_id
    )
    with slot_store.locked() as slot:
        assert slot is not None
        epoch = slot.claim(request_id)
        assert epoch == 1
        slot.mark_unknown(request_id, "timeout", expected_epoch=1)
    before = slot_store.inspect()
    assert before.lifecycle_state == "unknown"
    assert before.request_id == request_id
    assert before.owner_epoch == 1

    clock.advance(seconds=20)
    reconciler = SlotReconciler(scheduler, (slot_store,))
    report = reconciler.reconcile()

    assert report.cancel_pending == (job.id,)
    assert report.retried == ()
    assert report.dead_lettered == ()
    blocked_job = scheduler.get(job.id)
    assert blocked_job.state is JobState.CANCEL_PENDING
    assert blocked_job.attempts == 1
    assert blocked_job.lease_owner == "worker-1"

    # The unknown slot must remain untouched: no automatic operator_release.
    after = slot_store.inspect()
    assert after.lifecycle_state == "unknown"
    assert after.request_id == request_id
    assert after.owner_epoch == 1

    # No duplicate lease claim while the request remains blocked.
    assert scheduler.claim("worker-2") is None

    report_again = reconciler.reconcile()
    assert report_again.cancel_pending == ()
    assert scheduler.get(job.id).state is JobState.CANCEL_PENDING


def test_active_slot_blocks_expired_job_without_operator_release() -> None:
    clock = _FakeClock()
    scheduler = _scheduler(clock)
    request_id = uuid4()
    job = scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key="active-slot",
            priority=Priority.P2,
            payload={"query": "synthetic"},
            request_id=str(request_id),
        )
    ).job
    assert scheduler.claim("worker-1") is not None
    clock.advance(seconds=20)

    slot = _StaticSlot(
        SlotState(
            subscription_id=uuid4(),
            request_id=request_id,
            owner_epoch=1,
            lifecycle_state="active",
            unknown_reason=None,
            started_at=T0,
            updated_at=T0,
        )
    )
    report = SlotReconciler(scheduler, (slot,)).reconcile()
    assert report.cancel_pending == (job.id,)
    assert scheduler.get(job.id).state is JobState.CANCEL_PENDING
    assert slot.operator_release_calls == 0
    assert scheduler.claim("worker-2") is None


def test_idle_slot_retries_expired_lease_and_cancels_pending_job(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()
    scheduler = _scheduler(clock)
    slot_store = LLMSlotStore.initialize(
        tmp_path / "slot", subscription_id=uuid4()
    )
    assert slot_store.inspect().lifecycle_state == "idle"

    idle_job = scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key="idle-slot",
            priority=Priority.P2,
            payload={"query": "synthetic"},
            request_id="req-idle",
        )
    ).job
    claimed = scheduler.claim("worker-1")
    assert claimed is not None and claimed[0].id == idle_job.id

    clock.advance(seconds=20)
    reconciler = SlotReconciler(scheduler, (slot_store,))
    report = reconciler.reconcile()
    assert report.retried == (idle_job.id,)
    retried_job = scheduler.get(idle_job.id)
    assert retried_job.state is JobState.RETRY_WAIT
    assert retried_job.lease_owner is None
    assert retried_job.attempts == 1
    assert slot_store.inspect().lifecycle_state == "idle"
    # No automatic duplicate lease claim while retry backoff has not elapsed.
    assert scheduler.claim("worker-2") is None

    clock.advance(seconds=1)
    reclaimed = scheduler.claim("worker-3")
    assert reclaimed is not None
    assert reclaimed[0].id == idle_job.id
    assert reclaimed[0].attempts == 2
    # Exactly one lease was handed out.
    assert scheduler.claim("worker-4") is None

    # cancel_pending -> cancelled only while the slot is idle.
    cancel_scheduler = _scheduler(_FakeClock())
    cancel_target = cancel_scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key="cancel-pending",
            priority=Priority.P2,
            payload={"query": "synthetic"},
            request_id="req-cancel-pending",
        )
    ).job
    cancel_claim = cancel_scheduler.claim("worker-cancel")
    assert cancel_claim is not None and cancel_claim[0].id == cancel_target.id
    pending = cancel_scheduler.request_cancel(cancel_target.id)
    assert pending.state is JobState.CANCEL_PENDING

    idle_store = LLMSlotStore.initialize(
        tmp_path / "idle-slot", subscription_id=uuid4()
    )
    SlotReconciler(cancel_scheduler, (idle_store,)).reconcile()
    cancelled = cancel_scheduler.get(cancel_target.id)
    assert cancelled.state is JobState.CANCELLED
    assert cancelled.lease_owner is None


def test_reconciler_accepts_mapping_of_slot_stores(tmp_path: Path) -> None:
    clock = _FakeClock()
    scheduler = _scheduler(clock)
    slot_store = LLMSlotStore.initialize(
        tmp_path / "slot", subscription_id=uuid4()
    )
    assert SlotReconciler(scheduler, {uuid4(): slot_store}).reconcile().retried == ()
