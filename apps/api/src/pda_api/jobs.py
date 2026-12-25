"""Operator job and dead-letter API for the durable priority scheduler."""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field, model_validator

from pda_scheduler import (
    Job,
    JobBudget,
    JobConflict,
    JobError,
    JobMissing,
    JobState,
    JobUnavailable,
    PriorityJobScheduler,
    budget_exhausted,
)

type Authorize = Callable[[Request], Awaitable[UUID]]


class JobBudgetInput(BaseModel):
    max_tokens: int | None = Field(default=None, ge=0)
    max_time_ms: int | None = Field(default=None, ge=0)
    max_cost_micros: int | None = Field(default=None, ge=0)
    max_calls: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _at_least_one_limit(self) -> JobBudgetInput:
        if all(
            value is None
            for value in (
                self.max_tokens,
                self.max_time_ms,
                self.max_cost_micros,
                self.max_calls,
            )
        ):
            raise ValueError("job budget requires at least one limit")
        return self

    def to_budget(self) -> JobBudget:
        return JobBudget(
            max_tokens=self.max_tokens,
            max_time_ms=self.max_time_ms,
            max_cost_micros=self.max_cost_micros,
            max_calls=self.max_calls,
        )


class JobBudgetView(BaseModel):
    max_tokens: int | None = None
    max_time_ms: int | None = None
    max_cost_micros: int | None = None
    max_calls: int | None = None


class JobUsageView(BaseModel):
    tokens: int = 0
    time_ms: int = 0
    cost_micros: int = 0
    calls: int = 0


class JobView(BaseModel):
    id: str
    kind: str
    state: str
    priority: str
    attempts: int
    lease_epoch: int
    created_at: datetime
    updated_at: datetime
    next_attempt_at: datetime | None = None
    paused_reason: str | None = None
    cancel_reason: str | None = None
    last_error_code: str | None = None
    budget: JobBudgetView | None = None
    usage: JobUsageView
    version: int


class JobPage(BaseModel):
    items: list[JobView]


class JobPauseInput(BaseModel):
    expected_version: int | None = Field(default=None, ge=0)


class JobResumeInput(BaseModel):
    expected_version: int | None = Field(default=None, ge=0)
    budget: JobBudgetInput | None = None


class JobCancelInput(BaseModel):
    reason: str | None = Field(default=None, min_length=1, max_length=200)


class JobReleaseInput(BaseModel):
    expected_version: int | None = Field(default=None, ge=0)


def _job_version(job: Job) -> int:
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
            job.next_attempt_at.isoformat()
            if job.next_attempt_at is not None
            else None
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


def _job_view(job: Job) -> JobView:
    return JobView(
        id=job.id,
        kind=job.kind,
        state=job.state.value,
        priority=job.priority_effective.value,
        attempts=job.attempts,
        lease_epoch=job.lease_epoch,
        created_at=job.created_at,
        updated_at=job.updated_at,
        next_attempt_at=job.next_attempt_at,
        paused_reason=job.paused_reason,
        cancel_reason=job.cancel_reason,
        last_error_code=job.last_error_code,
        budget=(
            JobBudgetView(
                max_tokens=job.budget.max_tokens,
                max_time_ms=job.budget.max_time_ms,
                max_cost_micros=job.budget.max_cost_micros,
                max_calls=job.budget.max_calls,
            )
            if job.budget is not None
            else None
        ),
        usage=JobUsageView(
            tokens=job.usage.tokens,
            time_ms=job.usage.time_ms,
            cost_micros=job.usage.cost_micros,
            calls=job.usage.calls,
        ),
        version=_job_version(job),
    )


def _require_version(job: Job, expected_version: int | None) -> None:
    if expected_version is not None and _job_version(job) != expected_version:
        raise JobConflict("job version conflict")


class OpsJobAPI:
    """Job inspection and operator controls backed by `PriorityJobScheduler`."""

    def __init__(self, app: FastAPI, owner: Authorize) -> None:
        self._app = app
        self._owner = owner

    def _scheduler(self, request: Request) -> PriorityJobScheduler:
        scheduler = getattr(request.app.state, "job_scheduler", None)
        if not isinstance(scheduler, PriorityJobScheduler):
            raise HTTPException(503)
        return scheduler

    def _owner_allowed(self, request: Request, owner_id: UUID) -> bool:
        bound = getattr(request.app.state, "job_owner_id", None)
        return bound is None or bound == owner_id

    def _require_owner(self, request: Request, owner_id: UUID) -> None:
        if not self._owner_allowed(request, owner_id):
            raise HTTPException(404)

    async def list_jobs(
        self,
        request: Request,
        owner_id: UUID,
        state: JobState | None,
    ) -> JobPage:
        scheduler = self._scheduler(request)
        if not self._owner_allowed(request, owner_id):
            return JobPage(items=[])

        def load() -> list[Job]:
            states = (state,) if state is not None else None
            with scheduler.repository.transaction():
                return scheduler.repository.list_jobs(states=states)

        jobs = await asyncio.to_thread(load)
        return JobPage(items=[_job_view(job) for job in jobs])

    async def get_job(self, request: Request, owner_id: UUID, job_id: str) -> JobView:
        scheduler = self._scheduler(request)
        self._require_owner(request, owner_id)
        job = await asyncio.to_thread(scheduler.get, job_id)
        return _job_view(job)

    async def pause_job(
        self,
        request: Request,
        owner_id: UUID,
        job_id: str,
        body: JobPauseInput | None,
    ) -> JobView:
        scheduler = self._scheduler(request)
        self._require_owner(request, owner_id)
        expected_version = body.expected_version if body is not None else None

        def pause() -> Job:
            with scheduler.repository.transaction():
                job = scheduler.repository.get(job_id)
                if job is None:
                    raise JobMissing(f"job not found: {job_id}")
                _require_version(job, expected_version)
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
                    updated_at=datetime.now(UTC),
                )
                return scheduler.repository.put(updated)

        job = await asyncio.to_thread(pause)
        return _job_view(job)

    async def resume_job(
        self,
        request: Request,
        owner_id: UUID,
        job_id: str,
        body: JobResumeInput | None,
    ) -> JobView:
        scheduler = self._scheduler(request)
        self._require_owner(request, owner_id)
        expected_version = body.expected_version if body is not None else None
        requested_budget = (
            body.budget.to_budget()
            if body is not None and body.budget is not None
            else None
        )

        def resume() -> Job:
            job = scheduler.get(job_id)
            _require_version(job, expected_version)
            if job.state is not JobState.PAUSED:
                raise JobUnavailable(f"job {job_id} is not paused")
            resolved_budget = requested_budget
            if resolved_budget is None:
                if (
                    job.paused_reason == "budget"
                    or job.budget is None
                    or budget_exhausted(job.budget, job.usage)
                ):
                    raise JobConflict("resume requires a new job budget")
                resolved_budget = job.budget
            return scheduler.resume(job_id, budget=resolved_budget)

        job = await asyncio.to_thread(resume)
        return _job_view(job)

    async def cancel_job(
        self,
        request: Request,
        owner_id: UUID,
        job_id: str,
        body: JobCancelInput | None,
    ) -> JobView:
        scheduler = self._scheduler(request)
        self._require_owner(request, owner_id)
        reason = body.reason if body is not None else None
        job = await asyncio.to_thread(
            scheduler.request_cancel, job_id, reason=reason
        )
        return _job_view(job)

    async def release_job(
        self,
        request: Request,
        owner_id: UUID,
        job_id: str,
        body: JobReleaseInput | None,
    ) -> JobView:
        scheduler = self._scheduler(request)
        self._require_owner(request, owner_id)
        expected_version = body.expected_version if body is not None else None

        def release() -> Job:
            job = scheduler.get(job_id)
            _require_version(job, expected_version)
            if job.state is not JobState.CANCEL_PENDING:
                raise JobUnavailable(f"job {job_id} is not cancel_pending")
            return scheduler.release_cancel_pending(job_id)

        job = await asyncio.to_thread(release)
        return _job_view(job)

    async def list_dead_letters(
        self, request: Request, owner_id: UUID
    ) -> JobPage:
        scheduler = self._scheduler(request)
        if not self._owner_allowed(request, owner_id):
            return JobPage(items=[])

        def load() -> list[Job]:
            with scheduler.repository.transaction():
                return scheduler.repository.list_jobs(
                    states=(JobState.DEAD_LETTER,)
                )

        jobs = await asyncio.to_thread(load)
        return JobPage(items=[_job_view(job) for job in jobs])

    async def retry_dead_letter(
        self, request: Request, owner_id: UUID, job_id: str
    ) -> JobView:
        scheduler = self._scheduler(request)
        self._require_owner(request, owner_id)
        job = await asyncio.to_thread(scheduler.retry_dead_letter, job_id)
        return _job_view(job)

    def install(self) -> None:
        app = self._app
        Owner = Annotated[UUID, Depends(self._owner)]

        @app.get("/api/v1/jobs")
        async def list_jobs(
            request: Request,
            owner_id: Owner,
            state: JobState | None = None,
        ) -> JobPage:
            return await self.list_jobs(request, owner_id, state)

        @app.get("/api/v1/jobs/{job_id}")
        async def get_job(
            request: Request, owner_id: Owner, job_id: str
        ) -> JobView:
            return await self.get_job(request, owner_id, job_id)

        @app.post("/api/v1/jobs/{job_id}/pause")
        async def pause_job(
            request: Request,
            owner_id: Owner,
            job_id: str,
            body: JobPauseInput | None = None,
        ) -> JobView:
            return await self.pause_job(request, owner_id, job_id, body)

        @app.post("/api/v1/jobs/{job_id}/resume")
        async def resume_job(
            request: Request,
            owner_id: Owner,
            job_id: str,
            body: JobResumeInput | None = None,
        ) -> JobView:
            return await self.resume_job(request, owner_id, job_id, body)

        @app.post("/api/v1/jobs/{job_id}/cancellation")
        async def cancel_job(
            request: Request,
            owner_id: Owner,
            job_id: str,
            body: JobCancelInput | None = None,
        ) -> JobView:
            return await self.cancel_job(request, owner_id, job_id, body)

        @app.post("/api/v1/jobs/{job_id}/release")
        async def release_job(
            request: Request,
            owner_id: Owner,
            job_id: str,
            body: JobReleaseInput | None = None,
        ) -> JobView:
            return await self.release_job(request, owner_id, job_id, body)

        @app.get("/api/v1/dead-letters")
        async def list_dead_letters(
            request: Request, owner_id: Owner
        ) -> JobPage:
            return await self.list_dead_letters(request, owner_id)

        @app.post("/api/v1/dead-letters/{job_id}/retry")
        async def retry_dead_letter(
            request: Request, owner_id: Owner, job_id: str
        ) -> JobView:
            return await self.retry_dead_letter(request, owner_id, job_id)


def _install_job_error_handlers(app: FastAPI) -> None:
    async def missing(request: Request, _exc: Exception) -> Response:
        return request.app.state.error_response(
            request, 404, "not_found", "요청한 항목을 찾을 수 없습니다."
        )

    async def conflict(request: Request, _exc: Exception) -> Response:
        return request.app.state.error_response(
            request,
            409,
            "job_conflict",
            "작업 상태가 변경되어 처리할 수 없습니다.",
        )

    async def unavailable(request: Request, _exc: Exception) -> Response:
        return request.app.state.error_response(
            request,
            409,
            "job_unavailable",
            "현재 상태에서는 작업을 처리할 수 없습니다.",
        )

    async def storage_error(request: Request, _exc: Exception) -> Response:
        return request.app.state.error_response(
            request,
            503,
            "storage_unavailable",
            "작업 저장소에 연결할 수 없습니다.",
        )

    app.add_exception_handler(JobMissing, missing)
    app.add_exception_handler(JobConflict, conflict)
    app.add_exception_handler(JobUnavailable, unavailable)
    app.add_exception_handler(JobError, storage_error)


def install_jobs(app: FastAPI, owner: Authorize) -> OpsJobAPI:
    _install_job_error_handlers(app)
    api = OpsJobAPI(app, owner)
    api.install()
    return api


__all__ = ["OpsJobAPI", "install_jobs"]
