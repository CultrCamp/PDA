"""PostgreSQL job repository and migration 0029 tests (issue #30)."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import insert, inspect, select, text
from sqlalchemy.exc import IntegrityError

from pda_persistence.alembic_runner import (
    apply_migrations,
    migration_config,
)
from pda_persistence.db import (
    constraint_name,
    create_engine,
    create_sessionmaker,
    is_check_violation,
)
from pda_persistence.jobs import PostgresJobRepository
from pda_persistence.schema import (
    agent_run,
    inbox_consumption,
    job,
    job_attempt,
    outbox,
    owner,
)
from pda_scheduler import (
    AgentRunStart,
    AgentRunStatus,
    InboxKey,
    JobBudget,
    JobConflict,
    JobMissing,
    JobState,
    JobUsage,
    LeaseLost,
    NewJob,
    Priority,
    PriorityJobScheduler,
    RetryPolicy,
    SchedulerPolicy,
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


def _policy(
    *,
    max_attempts: int = 2,
    base_delay_ms: int = 1000,
    max_delay_ms: int = 10_000,
    lease_seconds: float = 30.0,
) -> SchedulerPolicy:
    return SchedulerPolicy(
        retry=RetryPolicy(
            max_attempts=max_attempts,
            base_delay_ms=base_delay_ms,
            max_delay_ms=max_delay_ms,
            jitter_ratio=0.0,
        ),
        lease_seconds=lease_seconds,
    )


async def _prepare(dsn: str):
    await apply_migrations(dsn, Path("migrations"))
    owner_id = uuid4()
    db_engine = create_engine(dsn, pool_size=6, pool_timeout=5.0, command_timeout=5.0)
    sessions = create_sessionmaker(db_engine)
    async with sessions() as session, session.begin():
        await session.execute(insert(owner).values(id=owner_id))
    repo_engine = create_engine(
        dsn, pool_size=10, pool_timeout=5.0, command_timeout=5.0
    )
    repo_sessions = create_sessionmaker(repo_engine)
    repo = PostgresJobRepository(
        repo_sessions, owner_id=owner_id, dispose_engine=repo_engine
    )
    return owner_id, repo, sessions, db_engine


async def _cleanup(repo: PostgresJobRepository, db_engine) -> None:
    repo.close()
    await db_engine.dispose()


def test_migration_0029_backfills_outbox_trace_id_and_downgrades(
    postgres_dsn: str,
) -> None:
    asyncio.run(_migration_exercise(postgres_dsn))


async def _migration_exercise(dsn: str) -> None:
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    try:
        async with engine.connect() as connection:

            def upgrade(sync_connection) -> None:
                cfg = migration_config()
                cfg.attributes["connection"] = sync_connection
                command.upgrade(cfg, "b7d2e9f4a1c3")

            await connection.run_sync(upgrade)
            await connection.commit()
        owner_id = uuid4()
        sessions = create_sessionmaker(engine)
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                outbox.insert().values(
                    event_id=uuid4(),
                    owner_id=owner_id,
                    topic="legacy.event",
                    entity_type="memory",
                    entity_id=uuid4(),
                    payload={"legacy": True},
                    schema_version=1,
                )
            )
        async with engine.connect() as connection:

            def upgrade_to_reversible_head(sync_connection) -> None:
                cfg = migration_config()
                cfg.attributes["connection"] = sync_connection
                command.upgrade(cfg, "9f3b7c2e5a81")

            await connection.run_sync(upgrade_to_reversible_head)
            await connection.commit()
        async with sessions() as session:
            row = (
                (
                    await session.execute(
                        select(outbox.c.trace_id).where(
                            outbox.c.topic == "legacy.event"
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert isinstance(row["trace_id"], UUID)
        async with engine.connect() as connection:

            def downgrade(sync_connection) -> None:
                cfg = migration_config()
                cfg.attributes["connection"] = sync_connection
                command.downgrade(cfg, "b7d2e9f4a1c3")

            await connection.run_sync(downgrade)
            await connection.commit()
        async with engine.connect() as connection:
            tables = await connection.run_sync(
                lambda sync: set(inspect(sync).get_table_names())
            )
            outbox_columns = await connection.run_sync(
                lambda sync: {
                    column["name"] for column in inspect(sync).get_columns("outbox")
                }
            )
        assert not {"job", "job_attempt", "agent_run", "inbox_consumption"} & tables
        assert "trace_id" not in outbox_columns
    finally:
        await engine.dispose()


def test_job_table_check_constraints(postgres_dsn: str) -> None:
    asyncio.run(_constraint_exercise(postgres_dsn))


async def _constraint_exercise(dsn: str) -> None:
    await apply_migrations(dsn, Path("migrations"))
    owner_id = uuid4()
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    sequence = 0
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))

        def base_values() -> dict:
            nonlocal sequence
            sequence += 1
            job_id = uuid4()
            return {
                "id": job_id,
                "owner_id": owner_id,
                "kind": "test",
                "priority_base": 2,
                "priority_effective": 2,
                "state": "queued",
                "idempotency_key": f"key-{uuid4()}",
                "request_hash": "hash",
                "max_attempts": 3,
                "sequence": sequence,
                "created_at": T0,
                "updated_at": T0,
            }

        valid = base_values()
        async with sessions() as session, session.begin():
            await session.execute(job.insert().values(**valid))

        async def expect_check(overrides: dict, constraint: str) -> None:
            values = base_values()
            values.update(overrides)
            with pytest.raises(IntegrityError) as info:
                async with sessions() as session, session.begin():
                    await session.execute(job.insert().values(**values))
            assert is_check_violation(info.value)
            assert constraint_name(info.value) == constraint

        await expect_check({"state": "bogus"}, "job_state_check")
        await expect_check(
            {"priority_base": 7, "priority_effective": 6},
            "job_priority_base_check",
        )
        await expect_check(
            {"priority_base": 3, "priority_effective": 5},
            "job_priority_order_check",
        )
        await expect_check(
            {"priority_base": 2, "priority_effective": 0},
            "job_priority_aging_check",
        )
        await expect_check({"state": "running"}, "job_lease_state_check")
        await expect_check(
            {"state": "queued", "lease_owner": "w", "lease_until": T0},
            "job_lease_state_check",
        )
        await expect_check({"budget": []}, "job_budget_check")
        await expect_check({"usage": []}, "job_usage_check")
        await expect_check({"payload": []}, "job_payload_check")
        same = uuid4()
        await expect_check(
            {"id": same, "parent_job_id": same}, "job_parent_not_self_check"
        )
        await expect_check({"attempts": -1}, "job_attempts_check")
        await expect_check({"max_attempts": 0}, "job_max_attempts_check")

        # job_attempt running/ended invariant and agent_run role/status checks.
        with pytest.raises(IntegrityError) as attempt_info:
            async with sessions() as session, session.begin():
                await session.execute(
                    job_attempt.insert().values(
                        id=uuid4(),
                        job_id=valid["id"],
                        attempt_no=1,
                        worker_id="w",
                        lease_epoch=1,
                        status="running",
                        started_at=T0,
                        ended_at=T0,
                    )
                )
        assert is_check_violation(attempt_info.value)
        assert constraint_name(attempt_info.value) == "job_attempt_running_check"

        with pytest.raises(IntegrityError) as run_info:
            async with sessions() as session, session.begin():
                await session.execute(
                    agent_run.insert().values(
                        id=uuid4(),
                        trace_id="trace-1",
                        job_id=valid["id"],
                        role="bogus",
                        prompt_version=1,
                        prompt_hash="hash",
                        input_refs=[],
                        status="started",
                        started_at=T0,
                    )
                )
        assert is_check_violation(run_info.value)
        assert constraint_name(run_info.value) == "agent_run_role_check"

        with pytest.raises(IntegrityError) as inbox_info:
            async with sessions() as session, session.begin():
                await session.execute(
                    inbox_consumption.insert().values(consumer="c", event_id="e")
                )
                await session.execute(
                    inbox_consumption.insert().values(consumer="c", event_id="e")
                )
        assert not is_check_violation(inbox_info.value)
    finally:
        await engine.dispose()


def test_scheduler_repository_round_trip(postgres_dsn: str) -> None:
    asyncio.run(_round_trip_exercise(postgres_dsn))


async def _round_trip_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    try:
        clock = FakeClock()
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(), clock=clock, rng=lambda: 0.0
        )
        payload = {"text": "raw user text TOP_SECRET", "password": "hunter2-secret"}
        first = scheduler.enqueue(
            NewJob(
                kind="chat",
                idempotency_key="chat-1",
                priority=Priority.P2,
                payload=payload,
                budget=JobBudget(max_tokens=100),
                request_id="req-1",
                trace_id="trace-1",
            )
        )
        assert first.created is True
        assert first.job.state is JobState.QUEUED
        assert first.job.sequence >= 1
        assert repo.get(first.job.id) == first.job
        assert repo.find_by_idempotency_key("chat-1") == first.job

        duplicate = scheduler.enqueue(
            NewJob(
                kind="chat",
                idempotency_key="chat-1",
                priority=Priority.P2,
                payload=dict(payload),
                budget=JobBudget(max_tokens=100),
                request_id="req-1",
                trace_id="trace-1",
            )
        )
        assert duplicate.created is False
        assert duplicate.job.id == first.job.id
        with pytest.raises(JobConflict):
            scheduler.enqueue(
                NewJob(
                    kind="chat",
                    idempotency_key="chat-1",
                    priority=Priority.P2,
                    payload={"text": "different"},
                )
            )

        claimed = scheduler.claim("worker-1", now=T0)
        assert claimed is not None
        running, lease = claimed
        assert running.id == first.job.id
        assert running.state is JobState.RUNNING
        assert running.attempts == 1
        assert running.lease_owner == "worker-1"
        assert running.lease_epoch == 1
        assert running.lease_expires_at == T0 + timedelta(seconds=30)
        assert lease.epoch == 1
        async with sessions() as session:
            attempts = (await session.execute(select(job_attempt))).mappings().all()
        assert len(attempts) == 1
        assert attempts[0]["attempt_no"] == 1
        assert attempts[0]["worker_id"] == "worker-1"
        assert attempts[0]["lease_epoch"] == 1
        assert attempts[0]["status"] == "running"
        assert attempts[0]["ended_at"] is None

        renewed = scheduler.renew_lease(lease, now=T0 + timedelta(seconds=10))
        assert renewed.expires_at == T0 + timedelta(seconds=40)
        stored = repo.get(first.job.id)
        assert stored is not None
        assert stored.lease_expires_at == renewed.expires_at

        checkpointed = scheduler.checkpoint(
            lease,
            checkpoint_ref="cp-1",
            usage=JobUsage(tokens=10),
            now=T0 + timedelta(seconds=15),
        )
        assert checkpointed.checkpoint_ref == "cp-1"
        assert checkpointed.usage.tokens == 10

        completed = scheduler.complete(
            lease,
            usage=JobUsage(tokens=20),
            result_ref="result-1",
            now=T0 + timedelta(seconds=20),
        )
        assert completed.state is JobState.SUCCEEDED
        assert completed.result_ref == "result-1"
        assert completed.lease_owner is None
        assert completed.lease_expires_at is None
        async with sessions() as session:
            attempt_row = (await session.execute(select(job_attempt))).mappings().one()
            stored_row = (
                (
                    await session.execute(
                        select(job).where(job.c.id == UUID(first.job.id))
                    )
                )
                .mappings()
                .one()
            )
        assert attempt_row["status"] == "succeeded"
        assert attempt_row["ended_at"] == T0 + timedelta(seconds=20)
        assert attempt_row["usage"]["tokens"] == 20
        assert stored_row["request_hash"] == first.job.idempotency_hash
        assert stored_row["max_attempts"] == 3
        assert stored_row["payload"] == payload

        counts = scheduler.counts()
        assert set(counts) == set(JobState)
        assert counts[JobState.SUCCEEDED] == 1
        assert counts[JobState.QUEUED] == 0
        listed = repo.list_jobs(states=(JobState.SUCCEEDED,))
        assert [item.id for item in listed] == [first.job.id]
        assert repo.list_jobs(states=(JobState.QUEUED,)) == []

        events = scheduler.outbox()
        assert sorted(event.topic for event in events) == sorted(
            ["job.enqueued", "job.started", "job.succeeded"]
        )
        for event in events:
            assert event.trace_id is not None
            serialized = str(event.payload)
            assert "TOP_SECRET" not in serialized
            assert "raw user text" not in serialized
            assert "hunter2-secret" not in serialized
            assert first.job.id in serialized
        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(outbox.c.trace_id, outbox.c.entity_type).where(
                            outbox.c.owner_id == owner_id
                        )
                    )
                )
                .mappings()
                .all()
            )
        assert len(rows) == 3
        assert {row["entity_type"] for row in rows} == {"job"}
        assert all(row["trace_id"] is not None for row in rows)
    finally:
        await _cleanup(repo, db_engine)


def test_concurrent_claims_have_single_winner(postgres_dsn: str) -> None:
    asyncio.run(_concurrent_claim_exercise(postgres_dsn))


async def _concurrent_claim_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id
    try:
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(), clock=FakeClock(), rng=lambda: 0.0
        )
        enqueued = scheduler.enqueue(
            NewJob(kind="chat", idempotency_key="race", priority=Priority.P2)
        )

        def claim(index: int):
            return scheduler.claim(f"worker-{index}", now=T0)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(claim, range(8)))
        winners = [result for result in results if result is not None]
        assert len(winners) == 1
        assert winners[0][0].id == enqueued.job.id
        assert winners[0][1].epoch == 1
        stored = repo.get(enqueued.job.id)
        assert stored is not None
        assert stored.state is JobState.RUNNING
        assert stored.attempts == 1
        assert stored.lease_epoch == 1
        async with sessions() as session:
            attempts = (await session.execute(select(job_attempt))).mappings().all()
        assert len(attempts) == 1
        assert attempts[0]["attempt_no"] == 1
    finally:
        await _cleanup(repo, db_engine)


def test_transaction_rollback_and_inbox_dedup(postgres_dsn: str) -> None:
    asyncio.run(_inbox_exercise(postgres_dsn))


async def _inbox_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id
    try:
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(), clock=FakeClock(), rng=lambda: 0.0
        )
        key = InboxKey(consumer="memory", event_id="evt-1")
        with pytest.raises(RuntimeError), repo.transaction():
            created = scheduler.enqueue(
                NewJob(
                    kind="tx",
                    idempotency_key="tx-key",
                    priority=Priority.P3,
                )
            )
            assert created.created is True
            assert repo.consume_inbox(key) is True
            assert repo.inbox_consumed(key) is True
            raise RuntimeError("rollback")
        assert repo.find_by_idempotency_key("tx-key") is None
        assert repo.inbox_consumed(key) is False
        assert repo.outbox() == ()
        async with sessions() as session:
            job_count = (await session.execute(select(job.c.id))).all()
            outbox_count = (await session.execute(select(outbox.c.event_id))).all()
            inbox_count = (
                await session.execute(select(inbox_consumption.c.consumer))
            ).all()
        assert job_count == []
        assert outbox_count == []
        assert inbox_count == []

        assert repo.consume_inbox(key) is True
        assert repo.consume_inbox(key) is False
        assert repo.inbox_consumed(key) is True

        concurrent_key = InboxKey(consumer="memory", event_id="evt-concurrent")

        def consume(_: int) -> bool:
            return repo.consume_inbox(concurrent_key)

        with ThreadPoolExecutor(max_workers=8) as pool:
            consumed = list(pool.map(consume, range(16)))
        assert consumed.count(True) == 1
    finally:
        await _cleanup(repo, db_engine)


def test_retry_backoff_dead_letter_and_retry(postgres_dsn: str) -> None:
    asyncio.run(_retry_exercise(postgres_dsn))


async def _retry_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id
    try:
        clock = FakeClock()
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(max_attempts=2), clock=clock, rng=lambda: 0.0
        )
        enqueued = scheduler.enqueue(
            NewJob(kind="chat", idempotency_key="retry", priority=Priority.P2)
        )
        claimed = scheduler.claim("worker-1", now=T0)
        assert claimed is not None
        _, lease = claimed
        waiting = scheduler.fail(lease, error_code="E_TEMP", retryable=True, now=T0)
        assert waiting.state is JobState.RETRY_WAIT
        assert waiting.next_attempt_at == T0 + timedelta(seconds=1)
        assert waiting.last_error_code == "E_TEMP"

        assert scheduler.claim("worker-2", now=T0 + timedelta(milliseconds=500)) is None
        second_claim = scheduler.claim("worker-2", now=T0 + timedelta(seconds=1))
        assert second_claim is not None
        second, second_lease = second_claim
        assert second.id == enqueued.job.id
        assert second.attempts == 2
        assert second.lease_epoch == 2
        dead = scheduler.fail(
            second_lease,
            error_code="E_TEMP",
            retryable=True,
            now=T0 + timedelta(seconds=2),
        )
        assert dead.state is JobState.DEAD_LETTER
        assert dead.lease_owner is None

        requeued = scheduler.retry_dead_letter(
            enqueued.job.id, now=T0 + timedelta(seconds=3)
        )
        assert requeued.state is JobState.QUEUED
        assert requeued.attempts == 0
        assert requeued.last_error_code is None
        third_claim = scheduler.claim("worker-3", now=T0 + timedelta(seconds=4))
        assert third_claim is not None
        third, third_lease = third_claim
        assert third.attempts == 1
        assert third.lease_epoch == 3
        scheduler.complete(third_lease, now=T0 + timedelta(seconds=5))
        async with sessions() as session:
            attempts = (
                (
                    await session.execute(
                        select(job_attempt).order_by(job_attempt.c.attempt_no)
                    )
                )
                .mappings()
                .all()
            )
        assert [row["attempt_no"] for row in attempts] == [1, 2, 3]
        assert [row["status"] for row in attempts] == [
            "failed",
            "failed",
            "succeeded",
        ]
        assert attempts[0]["error_code"] == "E_TEMP"
        assert attempts[2]["ended_at"] is not None
    finally:
        await _cleanup(repo, db_engine)


def test_yield_preserves_attempts_without_attempt_conflict(
    postgres_dsn: str,
) -> None:
    asyncio.run(_yield_attempts_exercise(postgres_dsn))


async def _yield_attempts_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id
    try:
        clock = FakeClock()
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(max_attempts=3), clock=clock, rng=lambda: 0.0
        )
        enqueued = scheduler.enqueue(
            NewJob(
                kind="research", idempotency_key="yield-budget", priority=Priority.P2
            )
        )
        for expected_epoch in (1, 2):
            claimed = scheduler.claim(f"worker-{expected_epoch}", now=T0)
            assert claimed is not None
            running, lease = claimed
            assert running.attempts == 1
            assert lease.epoch == expected_epoch
            yielded = scheduler.yield_job(
                lease,
                checkpoint_ref=f"cp-{expected_epoch}",
                now=T0 + timedelta(seconds=expected_epoch),
            )
            assert yielded.state is JobState.QUEUED
            assert yielded.attempts == 0

        third_claim = scheduler.claim("worker-3", now=T0 + timedelta(seconds=3))
        assert third_claim is not None
        third, third_lease = third_claim
        assert third.id == enqueued.job.id
        assert third.attempts == 1
        assert third.lease_epoch == 3
        retried = scheduler.fail(
            third_lease,
            error_code="E_TEMP",
            retryable=True,
            now=T0 + timedelta(seconds=4),
        )
        assert retried.state is JobState.RETRY_WAIT
        assert retried.attempts == 1

        async with sessions() as session:
            attempts = (
                (
                    await session.execute(
                        select(job_attempt).order_by(job_attempt.c.attempt_no)
                    )
                )
                .mappings()
                .all()
            )
        assert [row["attempt_no"] for row in attempts] == [1, 2, 3]
        assert [row["status"] for row in attempts] == [
            "paused",
            "paused",
            "failed",
        ]
        assert all(row["ended_at"] is not None for row in attempts)
    finally:
        await _cleanup(repo, db_engine)


def test_pause_budget_and_resume_requires_new_budget(postgres_dsn: str) -> None:
    asyncio.run(_pause_exercise(postgres_dsn))


async def _pause_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id
    try:
        clock = FakeClock()
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(max_attempts=3), clock=clock, rng=lambda: 0.0
        )
        enqueued = scheduler.enqueue(
            NewJob(
                kind="chat",
                idempotency_key="paused",
                priority=Priority.P2,
                budget=JobBudget(max_tokens=10),
            )
        )
        claimed = scheduler.claim("worker-1", now=T0)
        assert claimed is not None
        _, lease = claimed
        paused = scheduler.checkpoint(
            lease,
            checkpoint_ref="cp-budget",
            usage=JobUsage(tokens=10),
            now=T0 + timedelta(seconds=1),
        )
        assert paused.state is JobState.PAUSED
        assert paused.paused_reason == "budget"
        assert paused.lease_owner is None
        assert paused.lease_expires_at is None
        async with sessions() as session:
            attempt = (await session.execute(select(job_attempt))).mappings().one()
        assert attempt["status"] == "paused"
        assert attempt["ended_at"] is not None

        with pytest.raises(JobConflict):
            scheduler.resume(enqueued.job.id)
        with pytest.raises(JobConflict):
            scheduler.resume(enqueued.job.id, budget=JobBudget(max_tokens=10))
        resumed = scheduler.resume(
            enqueued.job.id,
            budget=JobBudget(max_tokens=50),
            now=T0 + timedelta(seconds=2),
        )
        assert resumed.state is JobState.QUEUED
        assert resumed.paused_reason is None
        assert resumed.budget == JobBudget(max_tokens=50)
        again = scheduler.claim("worker-2", now=T0 + timedelta(seconds=3))
        assert again is not None
        second, second_lease = again
        assert second.attempts == 2
        assert second.lease_epoch == 2
        completed = scheduler.complete(second_lease, now=T0 + timedelta(seconds=4))
        assert completed.state is JobState.SUCCEEDED
    finally:
        await _cleanup(repo, db_engine)


def test_cancel_pending_confirm_and_release(postgres_dsn: str) -> None:
    asyncio.run(_cancel_exercise(postgres_dsn))


async def _cancel_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id
    try:
        clock = FakeClock()
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(), clock=clock, rng=lambda: 0.0
        )
        queued = scheduler.enqueue(
            NewJob(kind="queued", idempotency_key="queued", priority=Priority.P2)
        )
        cancelled = scheduler.request_cancel(queued.job.id, reason="user", now=T0)
        assert cancelled.state is JobState.CANCELLED
        assert cancelled.cancel_reason == "user"
        assert cancelled.lease_owner is None

        running = scheduler.enqueue(
            NewJob(kind="running", idempotency_key="running", priority=Priority.P2)
        )
        claimed = scheduler.claim("worker-1", now=T0)
        assert claimed is not None
        _, lease = claimed
        pending = scheduler.request_cancel(
            running.job.id, reason="user", now=T0 + timedelta(seconds=1)
        )
        assert pending.state is JobState.CANCEL_PENDING
        assert pending.lease_owner == "worker-1"
        assert pending.lease_expires_at is not None
        async with sessions() as session:
            attempt = (
                (
                    await session.execute(
                        select(job_attempt).where(
                            job_attempt.c.job_id == UUID(running.job.id)
                        )
                    )
                )
                .mappings()
                .one()
            )
        assert attempt["status"] == "running"
        assert attempt["ended_at"] is None
        confirmed = scheduler.confirm_cancelled(lease, now=T0 + timedelta(seconds=2))
        assert confirmed.state is JobState.CANCELLED
        assert confirmed.lease_owner is None
        async with sessions() as session:
            attempt = (
                (
                    await session.execute(
                        select(job_attempt).where(
                            job_attempt.c.job_id == UUID(running.job.id)
                        )
                    )
                )
                .mappings()
                .one()
            )
        assert attempt["status"] == "cancelled"
        assert attempt["ended_at"] is not None

        releasing = scheduler.enqueue(
            NewJob(kind="releasing", idempotency_key="releasing", priority=Priority.P2)
        )
        claimed = scheduler.claim("worker-2", now=T0)
        assert claimed is not None
        pending2 = scheduler.request_cancel(
            releasing.job.id, now=T0 + timedelta(seconds=1)
        )
        assert pending2.state is JobState.CANCEL_PENDING
        released = scheduler.release_cancel_pending(
            releasing.job.id, now=T0 + timedelta(seconds=2)
        )
        assert released.state is JobState.CANCELLED
        assert released.lease_owner is None
    finally:
        await _cleanup(repo, db_engine)


def test_recover_expired_blocked_retry_and_dead_letter(postgres_dsn: str) -> None:
    asyncio.run(_recover_exercise(postgres_dsn))


async def _recover_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id
    try:
        clock = FakeClock()
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(max_attempts=2), clock=clock, rng=lambda: 0.0
        )
        blocked = scheduler.enqueue(
            NewJob(
                kind="blocked",
                idempotency_key="blocked",
                priority=Priority.P2,
                request_id="req-blocked",
            )
        )
        claimed = scheduler.claim("worker-1", now=T0)
        assert claimed is not None
        report = scheduler.recover_expired(
            now=T0 + timedelta(seconds=31), blocked_request_ids={"req-blocked"}
        )
        assert report.cancel_pending == (blocked.job.id,)
        assert report.retried == ()
        assert report.dead_lettered == ()
        stored = repo.get(blocked.job.id)
        assert stored is not None
        assert stored.state is JobState.CANCEL_PENDING
        assert stored.lease_owner == "worker-1"
        released = scheduler.release_cancel_pending(
            blocked.job.id, now=T0 + timedelta(seconds=32)
        )
        assert released.state is JobState.CANCELLED

        idle = scheduler.enqueue(
            NewJob(
                kind="idle",
                idempotency_key="idle",
                priority=Priority.P2,
                request_id="req-idle",
            )
        )
        claimed = scheduler.claim("worker-2", now=T0 + timedelta(seconds=40))
        assert claimed is not None
        assert claimed[0].id == idle.job.id
        expired_at = T0 + timedelta(seconds=71)
        report = scheduler.recover_expired(now=expired_at)
        assert report.retried == (idle.job.id,)
        stored = repo.get(idle.job.id)
        assert stored is not None
        assert stored.state is JobState.RETRY_WAIT
        assert stored.lease_owner is None
        assert stored.next_attempt_at == expired_at + timedelta(seconds=1)
        second = scheduler.claim("worker-3", now=expired_at + timedelta(seconds=1))
        assert second is not None
        assert second[0].attempts == 2
        second_expired_at = second[1].expires_at
        assert second_expired_at is not None
        report = scheduler.recover_expired(now=second_expired_at + timedelta(seconds=1))
        assert report.dead_lettered == (idle.job.id,)
        stored = repo.get(idle.job.id)
        assert stored is not None
        assert stored.state is JobState.DEAD_LETTER
        assert stored.lease_owner is None
        async with sessions() as session:
            attempts = (
                (
                    await session.execute(
                        select(job_attempt)
                        .where(job_attempt.c.job_id == UUID(idle.job.id))
                        .order_by(job_attempt.c.attempt_no)
                    )
                )
                .mappings()
                .all()
            )
        assert [row["status"] for row in attempts] == ["failed", "failed"]
        assert all(row["ended_at"] is not None for row in attempts)
    finally:
        await _cleanup(repo, db_engine)


def test_agent_run_lifecycle_and_sanitized_result(postgres_dsn: str) -> None:
    asyncio.run(_agent_run_exercise(postgres_dsn))


async def _agent_run_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id
    try:
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(), clock=FakeClock(), rng=lambda: 0.0
        )
        enqueued = scheduler.enqueue(
            NewJob(kind="research", idempotency_key="run", priority=Priority.P2)
        )
        job_id = enqueued.job.id
        run = AgentRunStart(
            trace_id="trace-1",
            job_id=job_id,
            role="research",
            prompt_version=2,
            prompt_sha256="prompt-hash",
            input_refs=("ref-1", "ref-2"),
            request_id="req-initial",
        )
        run_id = repo.begin_agent_run(run, now=T0)
        assert isinstance(UUID(run_id), UUID)
        repo.set_provider_request(run_id, "prov-1")
        assert repo.latest_provider_request(job_id) == "prov-1"

        second = AgentRunStart(
            trace_id="trace-1",
            job_id=job_id,
            role="memory",
            prompt_version=1,
            prompt_sha256="prompt-hash-2",
            input_refs=(),
            request_id=None,
        )
        second_id = repo.begin_agent_run(second, now=T0 + timedelta(seconds=1))
        assert repo.latest_provider_request(job_id) == "prov-1"
        repo.set_provider_request(second_id, "prov-2")
        assert repo.latest_provider_request(job_id) == "prov-2"

        repo.finish_agent_run(
            run_id,
            status=AgentRunStatus.SUCCEEDED,
            sanitized_result={"summary": "safe summary", "confidence": 0.9},
            now=T0 + timedelta(seconds=2),
        )
        repo.finish_agent_run(
            run_id,
            status=AgentRunStatus.SUCCEEDED,
            now=T0 + timedelta(seconds=3),
        )
        with pytest.raises(JobConflict):
            repo.finish_agent_run(run_id, status=AgentRunStatus.FAILED)
        with pytest.raises(JobMissing):
            repo.finish_agent_run(str(uuid4()), status=AgentRunStatus.SUCCEEDED)
        with pytest.raises(JobMissing):
            repo.set_provider_request(str(uuid4()), "prov-x")
        with pytest.raises(JobMissing):
            repo.begin_agent_run(
                AgentRunStart(
                    trace_id="trace-1",
                    job_id=str(uuid4()),
                    role="research",
                    prompt_version=1,
                    prompt_sha256="hash",
                )
            )
        with pytest.raises(ValueError):
            repo.finish_agent_run(run_id, status=AgentRunStatus.STARTED)

        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(agent_run).order_by(agent_run.c.started_at)
                    )
                )
                .mappings()
                .all()
            )
            columns = set(
                (
                    await session.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = 'agent_run'"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(rows) == 2
        first = rows[0]
        assert first["trace_id"] == "trace-1"
        assert first["role"] == "research"
        assert first["prompt_version"] == 2
        assert first["prompt_hash"] == "prompt-hash"
        assert first["input_refs"] == ["ref-1", "ref-2"]
        assert first["status"] == "succeeded"
        assert first["provider_request_id"] == "prov-1"
        assert first["sanitized_result"] == {
            "summary": "safe summary",
            "confidence": 0.9,
        }
        assert first["ended_at"] is not None
        assert "raw_reasoning" not in columns
        assert "reasoning" not in columns
        second_row = rows[1]
        assert second_row["role"] == "memory"
        assert second_row["status"] == "started"
        assert second_row["provider_request_id"] == "prov-2"
        assert second_row["ended_at"] is None
    finally:
        await _cleanup(repo, db_engine)


def test_stale_worker_snapshot_cannot_overwrite_operator_cancel(
    postgres_dsn: str,
) -> None:
    asyncio.run(_stale_cancel_exercise(postgres_dsn))


async def _stale_cancel_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id, sessions
    try:
        clock = FakeClock()
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(), clock=clock, rng=lambda: 0.0
        )
        enqueued = scheduler.enqueue(
            NewJob(
                kind="research",
                idempotency_key="stale",
                priority=Priority.P2,
                request_id="req-stale",
            )
        )
        job_id = enqueued.job.id
        claimed = scheduler.claim("worker-1", now=T0)
        assert claimed is not None
        _, lease = claimed
        stale = repo.get(job_id)
        assert stale is not None
        assert stale.state is JobState.RUNNING

        cancelled = scheduler.request_cancel(
            job_id, reason="operator", now=T0 + timedelta(seconds=1)
        )
        assert cancelled.state is JobState.CANCEL_PENDING

        with pytest.raises(LeaseLost):
            scheduler.checkpoint(
                lease, checkpoint_ref="cp-stale", now=T0 + timedelta(seconds=2)
            )
        with pytest.raises(LeaseLost):
            scheduler.complete(
                lease, usage=JobUsage(tokens=9), now=T0 + timedelta(seconds=2)
            )
        stored = repo.get(job_id)
        assert stored is not None
        assert stored.state is JobState.CANCEL_PENDING

        overwritten_running = replace(
            stale,
            state=JobState.RUNNING,
            checkpoint_ref="cp-stale",
            updated_at=T0 + timedelta(seconds=3),
        )
        overwritten_succeeded = replace(
            stale,
            state=JobState.SUCCEEDED,
            lease_owner=None,
            lease_expires_at=None,
            result_ref="stale",
            updated_at=T0 + timedelta(seconds=3),
        )
        for overwritten in (overwritten_running, overwritten_succeeded):
            with pytest.raises(JobConflict), repo.transaction():
                repo.put(overwritten)
        stored = repo.get(job_id)
        assert stored is not None
        assert stored.state is JobState.CANCEL_PENDING
    finally:
        await _cleanup(repo, db_engine)


def test_operator_cancel_transaction_blocks_stale_worker_write(
    postgres_dsn: str,
) -> None:
    asyncio.run(_concurrent_lock_exercise(postgres_dsn))


async def _concurrent_lock_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id, sessions
    try:

        def run_case(action: str) -> None:
            clock = FakeClock()
            scheduler = PriorityJobScheduler(
                repo, policy=_policy(), clock=clock, rng=lambda: 0.0
            )
            enqueued = scheduler.enqueue(
                NewJob(
                    kind="research",
                    idempotency_key=f"lock-{action}",
                    priority=Priority.P2,
                )
            )
            job_id = enqueued.job.id
            claimed = scheduler.claim("worker-1", now=T0)
            assert claimed is not None
            _, lease = claimed
            operator_locked = threading.Event()
            release = threading.Event()
            worker_attempting = threading.Event()
            results: list[str] = []

            def operator() -> None:
                with repo.transaction():
                    current = repo.get(job_id)
                    assert current is not None
                    repo.put(
                        replace(
                            current,
                            state=JobState.CANCEL_PENDING,
                            cancel_reason="operator",
                            updated_at=T0 + timedelta(seconds=1),
                        )
                    )
                    operator_locked.set()
                    release.wait(timeout=5)

            def worker() -> None:
                operator_locked.wait(timeout=5)
                worker_attempting.set()
                try:
                    if action == "checkpoint":
                        scheduler.checkpoint(
                            lease,
                            checkpoint_ref="cp-lock",
                            now=T0 + timedelta(seconds=2),
                        )
                    else:
                        scheduler.complete(lease, now=T0 + timedelta(seconds=2))
                    results.append("ok")
                except LeaseLost:
                    results.append("lease_lost")

            with ThreadPoolExecutor(max_workers=2) as pool:
                operator_future = pool.submit(operator)
                assert operator_locked.wait(timeout=5)
                worker_future = pool.submit(worker)
                assert worker_attempting.wait(timeout=5)
                time.sleep(0.3)
                release.set()
                operator_future.result(timeout=10)
                worker_future.result(timeout=10)
            assert results == ["lease_lost"], action
            stored = repo.get(job_id)
            assert stored is not None
            assert stored.state is JobState.CANCEL_PENDING

        for action in ("checkpoint", "complete"):
            run_case(action)
    finally:
        await _cleanup(repo, db_engine)


def test_postgres_list_jobs_filters_kinds(postgres_dsn: str) -> None:
    asyncio.run(_kinds_filter_exercise(postgres_dsn))


async def _kinds_filter_exercise(dsn: str) -> None:
    owner_id, repo, sessions, db_engine = await _prepare(dsn)
    del owner_id, sessions
    try:
        scheduler = PriorityJobScheduler(
            repo, policy=_policy(), clock=FakeClock(), rng=lambda: 0.0
        )
        chat = scheduler.enqueue(
            NewJob(kind="chat", idempotency_key="kind-chat", priority=Priority.P2)
        ).job
        research = scheduler.enqueue(
            NewJob(
                kind="research", idempotency_key="kind-research", priority=Priority.P2
            )
        ).job
        proactive = scheduler.enqueue(
            NewJob(
                kind="proactive", idempotency_key="kind-proactive", priority=Priority.P2
            )
        ).job

        assert [item.id for item in repo.list_jobs()] == [
            chat.id,
            research.id,
            proactive.id,
        ]
        assert [item.id for item in repo.list_jobs(kinds=None)] == [
            chat.id,
            research.id,
            proactive.id,
        ]
        assert [
            item.id for item in repo.list_jobs(kinds=("research", "proactive"))
        ] == [research.id, proactive.id]
        assert repo.list_jobs(kinds=()) == []
        assert repo.list_jobs(kinds={"missing"}) == []
        assert [item.id for item in repo.list_jobs(kinds={"chat"})] == [chat.id]
        assert [
            item.id
            for item in repo.list_jobs(
                states=(JobState.QUEUED,), kinds=("chat", "research")
            )
        ] == [chat.id, research.id]

        claimed = scheduler.claim("worker-1", now=T0, kinds=("proactive",))
        assert claimed is not None
        assert claimed[0].id == proactive.id
        assert scheduler.claim("worker-1", now=T0, kinds=("proactive",)) is None
    finally:
        await _cleanup(repo, db_engine)
