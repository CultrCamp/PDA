"""PostgreSQL adapter for the synchronous scheduler repository contract.

`PriorityJobScheduler` owns all state transitions and calls the synchronous
`JobRepository` protocol inside `transaction()`.  This adapter runs the async
SQLAlchemy work on a dedicated background event loop and pins one
`AsyncSession` per transaction so every call inside the transaction shares
the same database transaction.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Self
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pda_persistence.db import is_unique_violation, session_scope
from pda_persistence.schema import (
    agent_run,
    inbox_consumption,
    job,
    job_attempt,
    job_sequence_seq,
    outbox,
)
from pda_scheduler.model import (
    AgentRunStart,
    AgentRunStatus,
    InboxKey,
    InMemoryOutboxEvent,
    Job,
    JobBudget,
    JobConflict,
    JobError,
    JobMissing,
    JobState,
    JobUnavailable,
    JobUsage,
    Priority,
)


def _require_non_empty(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _as_uuid(value: str, name: str) -> UUID:
    try:
        return UUID(value)
    except (TypeError, ValueError, AttributeError) as error:
        raise JobMissing(f"invalid {name}: {value!r}") from error


def _optional_uuid(value: str | None, name: str) -> UUID | None:
    if value is None:
        return None
    return _as_uuid(value, name)


def _trace_uuid(trace_id: str | None, fallback: str) -> UUID:
    candidate = trace_id if trace_id is not None else fallback
    try:
        return UUID(candidate)
    except TypeError, ValueError, AttributeError:
        return uuid5(NAMESPACE_URL, f"pda:job-trace:{candidate}")


def _event_uuid(event_id: str) -> UUID:
    try:
        return UUID(event_id)
    except TypeError, ValueError, AttributeError:
        return uuid5(NAMESPACE_URL, f"pda:outbox-event:{event_id}")


def _budget_to_json(budget: JobBudget | None) -> dict[str, int | None] | None:
    if budget is None:
        return None
    return {
        "max_tokens": budget.max_tokens,
        "max_time_ms": budget.max_time_ms,
        "max_cost_micros": budget.max_cost_micros,
        "max_calls": budget.max_calls,
    }


def _budget_from_json(value: Mapping[str, Any] | None) -> JobBudget | None:
    if value is None:
        return None
    return JobBudget(
        max_tokens=value.get("max_tokens"),
        max_time_ms=value.get("max_time_ms"),
        max_cost_micros=value.get("max_cost_micros"),
        max_calls=value.get("max_calls"),
    )


def _usage_to_json(usage: JobUsage) -> dict[str, int]:
    return {
        "tokens": usage.tokens,
        "time_ms": usage.time_ms,
        "cost_micros": usage.cost_micros,
        "calls": usage.calls,
    }


def _usage_from_json(value: Mapping[str, Any] | None) -> JobUsage:
    data = dict(value or {})
    return JobUsage(
        tokens=int(data.get("tokens", 0)),
        time_ms=int(data.get("time_ms", 0)),
        cost_micros=int(data.get("cost_micros", 0)),
        calls=int(data.get("calls", 0)),
    )


def _priority(value: Priority | str) -> Priority:
    return value if isinstance(value, Priority) else Priority(value)


def _job_from_row(row: Mapping[str, Any]) -> Job:
    return Job(
        id=str(row["id"]),
        kind=row["kind"],
        idempotency_key=row["idempotency_key"],
        idempotency_hash=row["request_hash"],
        payload=dict(row["payload"] or {}),
        priority_base=Priority(f"P{int(row['priority_base'])}"),
        priority_effective=Priority(f"P{int(row['priority_effective'])}"),
        state=JobState(row["state"]),
        sequence=int(row["sequence"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        parent_job_id=(
            str(row["parent_job_id"]) if row["parent_job_id"] is not None else None
        ),
        request_id=row["request_id"],
        trace_id=row["trace_id"],
        due_at=row["due_at"],
        attempts=int(row["attempts"]),
        lease_owner=row["lease_owner"],
        lease_epoch=int(row["lease_epoch"]),
        lease_expires_at=row["lease_until"],
        budget=_budget_from_json(row["budget"]),
        usage=_usage_from_json(row["usage"]),
        checkpoint_ref=row["checkpoint_ref"],
        last_error_code=row["last_error_code"],
        next_attempt_at=row["next_attempt_at"],
        paused_reason=row["paused_reason"],
        cancel_reason=row["cancel_reason"],
        result_ref=row["result_ref"],
        version=int(row["version"]),
    )


def _job_values(job_value: Job) -> dict[str, Any]:
    return {
        "id": _as_uuid(job_value.id, "job id"),
        "kind": job_value.kind,
        "trace_id": job_value.trace_id,
        "parent_job_id": _optional_uuid(job_value.parent_job_id, "parent_job_id"),
        "priority_base": _priority(job_value.priority_base).rank,
        "priority_effective": _priority(job_value.priority_effective).rank,
        "state": JobState(job_value.state).value,
        "idempotency_key": job_value.idempotency_key,
        "request_hash": job_value.idempotency_hash,
        "due_at": job_value.due_at,
        "next_attempt_at": job_value.next_attempt_at,
        "attempts": int(job_value.attempts),
        "lease_owner": job_value.lease_owner,
        "lease_epoch": int(job_value.lease_epoch),
        "lease_until": job_value.lease_expires_at,
        "budget": _budget_to_json(job_value.budget),
        "usage": _usage_to_json(job_value.usage),
        "checkpoint_ref": job_value.checkpoint_ref,
        "payload": dict(job_value.payload),
        "last_error_code": job_value.last_error_code,
        "request_id": job_value.request_id,
        "paused_reason": job_value.paused_reason,
        "cancel_reason": job_value.cancel_reason,
        "result_ref": job_value.result_ref,
        "updated_at": job_value.updated_at,
    }


class PostgresJobRepository:
    """Synchronous `JobRepository` backed by PostgreSQL.

    A dedicated event loop thread owns all asyncpg connections used by this
    repository.  Pass an engine created for this repository (for example with
    `create_null_pool_engine`) so pooled connections never cross event loops.
    """

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        owner_id: UUID,
        dispose_engine: AsyncEngine | None = None,
        max_attempts: int = 3,
    ) -> None:
        if not isinstance(owner_id, UUID):
            raise TypeError("owner_id must be a UUID")
        if type(max_attempts) is not int or max_attempts < 1:
            raise ValueError("max_attempts must be an integer >= 1")
        self._sessions = sessions
        self._owner_id = owner_id
        self._dispose_engine = dispose_engine
        self._max_attempts = max_attempts
        self._local = threading.local()
        self._closed = False
        self._ready = threading.Event()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop_main, name="pda-job-repository", daemon=True
        )
        self._thread.start()
        self._ready.wait()

    def _loop_main(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        self._loop.run_forever()

    def _run_on_loop(self, coroutine):
        if self._closed:
            raise JobUnavailable("job repository is closed")
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        try:
            return future.result()
        except JobError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as error:
            raise JobUnavailable(str(error)) from error

    async def _open_transaction(self) -> AsyncSession:
        session = self._sessions()
        await session.begin()
        return session

    async def _close_transaction(self, session: AsyncSession, commit: bool) -> None:
        try:
            if commit:
                await session.commit()
            else:
                await session.rollback()
        finally:
            await session.close()

    def _execute(self, operation, *, write: bool):
        session = getattr(self._local, "session", None)

        async def runner():
            if session is not None:
                return await operation(session)
            async with session_scope(self._sessions) as own:
                if write:
                    async with own.begin():
                        return await operation(own)
                return await operation(own)

        return self._run_on_loop(runner())

    @contextmanager
    def transaction(self) -> Generator[None]:
        depth = getattr(self._local, "depth", 0)
        if depth > 0:
            self._local.depth = depth + 1
            try:
                yield
            finally:
                self._local.depth -= 1
            return
        session = self._run_on_loop(self._open_transaction())
        self._local.session = session
        self._local.depth = 1
        try:
            yield
        except BaseException:
            self._local.session = None
            self._local.depth = 0
            self._run_on_loop(self._close_transaction(session, False))
            raise
        else:
            self._local.session = None
            self._local.depth = 0
            self._run_on_loop(self._close_transaction(session, True))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def get(self, job_id: str) -> Job | None:
        _require_non_empty(job_id, "job_id")
        try:
            job_uuid = UUID(job_id)
        except ValueError:
            return None

        async def operation(session: AsyncSession) -> Job | None:
            statement = select(job).where(
                job.c.id == job_uuid,
                job.c.owner_id == self._owner_id,
            )
            if getattr(self._local, "session", None) is not None:
                statement = statement.with_for_update()
            row = (await session.execute(statement)).mappings().first()
            return _job_from_row(row) if row is not None else None

        return self._execute(operation, write=False)

    def find_by_idempotency_key(self, key: str) -> Job | None:
        _require_non_empty(key, "idempotency_key")

        async def operation(session: AsyncSession) -> Job | None:
            row = (
                (
                    await session.execute(
                        select(job).where(
                            job.c.owner_id == self._owner_id,
                            job.c.idempotency_key == key,
                        )
                    )
                )
                .mappings()
                .first()
            )
            return _job_from_row(row) if row is not None else None

        return self._execute(operation, write=False)

    def put(self, job_value: Job) -> Job:
        if not isinstance(job_value, Job):
            raise TypeError("job must be a Job")

        async def operation(session: AsyncSession) -> Job:
            values = _job_values(job_value)
            job_uuid = values["id"]
            existing_key = (
                (
                    await session.execute(
                        select(job.c.id)
                        .where(
                            job.c.owner_id == self._owner_id,
                            job.c.idempotency_key == job_value.idempotency_key,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if existing_key is not None and existing_key["id"] != job_uuid:
                raise JobConflict("idempotency key already belongs to another job")
            existing = (
                (
                    await session.execute(
                        select(job)
                        .where(
                            job.c.id == job_uuid,
                            job.c.owner_id == self._owner_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            try:
                if existing is None:
                    row = (
                        (
                            await session.execute(
                                insert(job)
                                .values(
                                    **values,
                                    owner_id=self._owner_id,
                                    sequence=int(job_value.sequence),
                                    max_attempts=self._max_attempts,
                                    version=1,
                                    created_at=job_value.created_at,
                                )
                                .returning(job)
                            )
                        )
                        .mappings()
                        .first()
                    )
                    old_state = None
                else:
                    row = (
                        (
                            await session.execute(
                                update(job)
                                .where(
                                    job.c.id == job_uuid,
                                    job.c.owner_id == self._owner_id,
                                    job.c.version == int(job_value.version),
                                )
                                .values(
                                    **values,
                                    version=job.c.version + 1,
                                )
                                .returning(job)
                            )
                        )
                        .mappings()
                        .first()
                    )
                    if row is None:
                        raise JobConflict("stale job version")
                    old_state = existing["state"]
            except SQLAlchemyError as error:
                if is_unique_violation(error):
                    raise JobConflict(
                        "idempotency key or sequence already belongs to another job"
                    ) from error
                raise
            assert row is not None
            await self._record_attempt(session, old_state, job_value)
            return _job_from_row(row)

        return self._execute(operation, write=True)

    async def _record_attempt(
        self, session: AsyncSession, old_state: str | None, job_value: Job
    ) -> None:
        job_uuid = _as_uuid(job_value.id, "job id")
        new_state = JobState(job_value.state).value
        usage = _usage_to_json(job_value.usage)
        if new_state == "running" and old_state != "running":
            next_attempt = await session.scalar(
                select(func.coalesce(func.max(job_attempt.c.attempt_no), 0) + 1)
                .select_from(job_attempt)
                .where(job_attempt.c.job_id == job_uuid)
            )
            await session.execute(
                insert(job_attempt).values(
                    id=uuid4(),
                    job_id=job_uuid,
                    attempt_no=int(next_attempt or 1),
                    worker_id=job_value.lease_owner or "",
                    lease_epoch=int(job_value.lease_epoch),
                    status="running",
                    started_at=job_value.updated_at,
                    ended_at=None,
                    error_code=None,
                    usage=usage,
                )
            )
            return
        if old_state == "running" and new_state == "running":
            await session.execute(
                update(job_attempt)
                .where(
                    job_attempt.c.job_id == job_uuid,
                    job_attempt.c.status == "running",
                )
                .values(usage=usage)
            )
            return
        if old_state in {"running", "cancel_pending"} and new_state not in {
            "running",
            "cancel_pending",
        }:
            status = {
                "succeeded": "succeeded",
                "cancelled": "cancelled",
                "paused": "paused",
                "queued": "paused",
            }.get(new_state, "failed")
            await session.execute(
                update(job_attempt)
                .where(
                    job_attempt.c.job_id == job_uuid,
                    job_attempt.c.status == "running",
                )
                .values(
                    status=status,
                    ended_at=job_value.updated_at,
                    error_code=job_value.last_error_code,
                    usage=usage,
                )
            )

    def list_jobs(
        self,
        states: Collection[JobState] | None = None,
        *,
        for_update: bool = False,
        kinds: Collection[str] | None = None,
    ) -> list[Job]:
        selected = (
            [JobState(state).value for state in states] if states is not None else None
        )
        selected_kinds = list(kinds) if kinds is not None else None

        async def operation(session: AsyncSession) -> list[Job]:
            statement = (
                select(job)
                .where(job.c.owner_id == self._owner_id)
                .order_by(job.c.sequence)
            )
            if selected is not None:
                statement = statement.where(job.c.state.in_(selected))
            if selected_kinds is not None:
                statement = statement.where(job.c.kind.in_(selected_kinds))
            if for_update and getattr(self._local, "session", None) is not None:
                statement = statement.with_for_update()
            rows = (await session.execute(statement)).mappings().all()
            return [_job_from_row(row) for row in rows]

        return self._execute(operation, write=False)

    def counts(self) -> dict[JobState, int]:
        async def operation(session: AsyncSession) -> dict[JobState, int]:
            result = {state: 0 for state in JobState}
            rows = (
                await session.execute(
                    select(job.c.state, func.count())
                    .where(job.c.owner_id == self._owner_id)
                    .group_by(job.c.state)
                )
            ).all()
            for state, count in rows:
                result[JobState(state)] = int(count)
            return result

        return self._execute(operation, write=False)

    def next_sequence(self) -> int:
        async def operation(session: AsyncSession) -> int:
            value = await session.scalar(select(job_sequence_seq.next_value()))
            assert value is not None
            return int(value)

        return self._execute(operation, write=True)

    def append_outbox(self, event: InMemoryOutboxEvent) -> None:
        if not isinstance(event, InMemoryOutboxEvent):
            raise TypeError("event must be an InMemoryOutboxEvent")
        payload = dict(event.payload)
        job_id = payload.get("job_id")
        try:
            entity_id = UUID(str(job_id)) if job_id is not None else None
        except TypeError, ValueError, AttributeError:
            entity_id = None

        async def operation(session: AsyncSession) -> None:
            await session.execute(
                insert(outbox).values(
                    event_id=_event_uuid(event.event_id),
                    owner_id=self._owner_id,
                    topic=event.topic,
                    entity_type="job",
                    entity_id=entity_id or _event_uuid(event.event_id),
                    payload=payload,
                    schema_version=int(event.schema_version),
                    created_at=event.created_at,
                    trace_id=_trace_uuid(event.trace_id, event.event_id),
                )
            )

        self._execute(operation, write=True)

    def outbox(self) -> tuple[InMemoryOutboxEvent, ...]:
        async def operation(session: AsyncSession) -> tuple[InMemoryOutboxEvent, ...]:
            rows = (
                (
                    await session.execute(
                        select(outbox)
                        .where(
                            outbox.c.owner_id == self._owner_id,
                            outbox.c.entity_type == "job",
                        )
                        .order_by(outbox.c.created_at, outbox.c.event_id)
                    )
                )
                .mappings()
                .all()
            )
            return tuple(
                InMemoryOutboxEvent(
                    event_id=str(row["event_id"]),
                    topic=row["topic"],
                    payload=dict(row["payload"] or {}),
                    created_at=row["created_at"],
                    schema_version=int(row["schema_version"]),
                    trace_id=str(row["trace_id"]) if row["trace_id"] else None,
                )
                for row in rows
            )

        return self._execute(operation, write=False)

    def consume_inbox(self, key: InboxKey) -> bool:
        if not isinstance(key, InboxKey):
            raise TypeError("key must be an InboxKey")

        async def operation(session: AsyncSession) -> bool:
            statement = (
                insert(inbox_consumption)
                .values(consumer=key.consumer, event_id=key.event_id)
                .on_conflict_do_nothing(index_elements=["consumer", "event_id"])
                .returning(inbox_consumption.c.consumer)
            )
            return (await session.execute(statement)).first() is not None

        return self._execute(operation, write=True)

    def inbox_consumed(self, key: InboxKey) -> bool:
        if not isinstance(key, InboxKey):
            raise TypeError("key must be an InboxKey")

        async def operation(session: AsyncSession) -> bool:
            row = (
                await session.execute(
                    select(inbox_consumption.c.consumer).where(
                        inbox_consumption.c.consumer == key.consumer,
                        inbox_consumption.c.event_id == key.event_id,
                    )
                )
            ).first()
            return row is not None

        return self._execute(operation, write=False)

    def begin_agent_run(
        self, run: AgentRunStart, *, now: datetime | None = None
    ) -> str:
        if not isinstance(run, AgentRunStart):
            raise TypeError("run must be an AgentRunStart")
        if run.status is not AgentRunStatus.STARTED:
            raise ValueError("agent run must start in the started status")
        job_uuid = _as_uuid(run.job_id, "job_id")
        started_at = now if now is not None else datetime.now(UTC)

        async def operation(session: AsyncSession) -> str:
            exists = await session.scalar(
                select(job.c.id).where(
                    job.c.id == job_uuid,
                    job.c.owner_id == self._owner_id,
                )
            )
            if exists is None:
                raise JobMissing(f"job not found: {run.job_id}")
            run_id = uuid4()
            await session.execute(
                insert(agent_run).values(
                    id=run_id,
                    trace_id=run.trace_id,
                    job_id=job_uuid,
                    role=run.role,
                    prompt_version=int(run.prompt_version),
                    prompt_hash=run.prompt_sha256,
                    input_refs=list(run.input_refs),
                    sanitized_result=None,
                    status=AgentRunStatus.STARTED.value,
                    error_code=None,
                    provider_request_id=run.request_id,
                    started_at=started_at,
                    ended_at=None,
                )
            )
            return str(run_id)

        return self._execute(operation, write=True)

    def set_provider_request(self, run_id: str, provider_request_id: str) -> None:
        _require_non_empty(run_id, "run_id")
        _require_non_empty(provider_request_id, "provider_request_id")
        run_uuid = _as_uuid(run_id, "run_id")

        async def operation(session: AsyncSession) -> None:
            row = (
                await session.execute(
                    update(agent_run)
                    .where(
                        agent_run.c.id == run_uuid,
                        agent_run.c.job_id.in_(
                            select(job.c.id).where(job.c.owner_id == self._owner_id)
                        ),
                    )
                    .values(provider_request_id=provider_request_id)
                    .returning(agent_run.c.id)
                )
            ).first()
            if row is None:
                raise JobMissing(f"agent run not found: {run_id}")

        self._execute(operation, write=True)

    def finish_agent_run(
        self,
        run_id: str,
        *,
        status: AgentRunStatus,
        sanitized_result: Mapping[str, Any] | None = None,
        error_code: str | None = None,
        now: datetime | None = None,
    ) -> None:
        _require_non_empty(run_id, "run_id")
        run_uuid = _as_uuid(run_id, "run_id")
        if not isinstance(status, AgentRunStatus):
            status = AgentRunStatus(status)
        if status is AgentRunStatus.STARTED:
            raise ValueError("finish_agent_run requires a terminal status")
        if sanitized_result is not None and not isinstance(sanitized_result, Mapping):
            raise TypeError("sanitized_result must be a mapping")
        ended_at = now if now is not None else datetime.now(UTC)

        async def operation(session: AsyncSession) -> None:
            row = (
                (
                    await session.execute(
                        select(agent_run)
                        .where(
                            agent_run.c.id == run_uuid,
                            agent_run.c.job_id.in_(
                                select(job.c.id).where(job.c.owner_id == self._owner_id)
                            ),
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise JobMissing(f"agent run not found: {run_id}")
            if row["status"] != AgentRunStatus.STARTED.value:
                if row["status"] == status.value:
                    return
                raise JobConflict("agent run already finished with another status")
            await session.execute(
                update(agent_run)
                .where(agent_run.c.id == run_uuid)
                .values(
                    status=status.value,
                    sanitized_result=(
                        dict(sanitized_result) if sanitized_result is not None else None
                    ),
                    error_code=error_code,
                    ended_at=ended_at,
                )
            )

        self._execute(operation, write=True)

    def latest_provider_request(self, job_id: str) -> str | None:
        _require_non_empty(job_id, "job_id")
        job_uuid = _as_uuid(job_id, "job_id")

        async def operation(session: AsyncSession) -> str | None:
            value = await session.scalar(
                select(agent_run.c.provider_request_id)
                .join(job, job.c.id == agent_run.c.job_id)
                .where(
                    agent_run.c.job_id == job_uuid,
                    job.c.owner_id == self._owner_id,
                    agent_run.c.provider_request_id.is_not(None),
                )
                .order_by(agent_run.c.started_at.desc(), agent_run.c.id.desc())
                .limit(1)
            )
            return str(value) if value is not None else None

        return self._execute(operation, write=False)

    def close(self) -> None:
        if self._closed:
            return
        try:
            if self._dispose_engine is not None:
                self._run_on_loop(self._dispose_engine.dispose())
        finally:
            self._closed = True
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5)
            if not self._loop.is_running():
                self._loop.close()
