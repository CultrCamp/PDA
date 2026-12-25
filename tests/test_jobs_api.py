"""Ops job API, diagnostics, metrics, and owner isolation tests (issue #30)."""

from __future__ import annotations

from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_persistence.chat import TurnState, WorkerHealth
from pda_scheduler import (
    InMemoryJobRepository,
    JobBudget,
    JobState,
    JobUsage,
    NewJob,
    Priority,
    PriorityJobScheduler,
    RetryPolicy,
    SchedulerPolicy,
)

ORIGIN = "http://testserver"


class _FakeDiagnostics:
    def __init__(self, health: WorkerHealth | None = None) -> None:
        self._health = health or WorkerHealth(
            status="ready", heartbeat_age_seconds=1.0
        )

    async def worker_health(self) -> WorkerHealth:
        return self._health

    async def job_counts(self, owner_id: UUID) -> dict[TurnState, int]:
        del owner_id
        return {}


def _scheduler(
    *, max_attempts: int = 3
) -> PriorityJobScheduler:
    return PriorityJobScheduler(
        InMemoryJobRepository(),
        policy=SchedulerPolicy(
            retry=RetryPolicy(
                max_attempts=max_attempts,
                base_delay_ms=1000,
                max_delay_ms=1000,
                jitter_ratio=0.0,
            ),
            lease_seconds=30.0,
        ),
        rng=lambda: 0.0,
    )


def _app(
    owner_id: UUID,
    scheduler: PriorityJobScheduler,
    *,
    bound_owner: UUID | None = None,
    diagnostics: bool = True,
):
    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.job_scheduler = scheduler
    app.state.job_repository = scheduler.repository
    app.state.job_owner_id = bound_owner if bound_owner is not None else owner_id
    if diagnostics:
        app.state.diagnostics = _FakeDiagnostics()
    return app


def _headers() -> dict[str, str]:
    return {"Origin": ORIGIN}


def _enqueue(
    scheduler: PriorityJobScheduler,
    key: str,
    *,
    priority: Priority = Priority.P2,
    budget: JobBudget | None = None,
    payload: dict[str, object] | None = None,
) -> str:
    return scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key=key,
            priority=priority,
            payload=payload or {"query": "synthetic"},
            budget=budget,
            trace_id=f"trace-{key}",
        )
    ).job.id


def test_jobs_api_requires_authentication_and_isolates_owner() -> None:
    owner_a = uuid4()
    owner_b = uuid4()
    scheduler = _scheduler()
    job_id = _enqueue(scheduler, "owner-a")

    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/api/v1/jobs").status_code == 401
        assert anonymous.get(f"/api/v1/jobs/{job_id}").status_code == 401
        assert anonymous.get("/api/v1/dead-letters").status_code == 401

    app_a = _app(owner_a, scheduler)
    with TestClient(app_a) as client:
        assert client.get("/api/v1/jobs").status_code == 200
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 200

    app_b = _app(owner_b, scheduler, bound_owner=owner_a)
    with TestClient(app_b) as client:
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404
        assert client.get("/api/v1/jobs").json() == {"items": []}
        paused = client.post(
            f"/api/v1/jobs/{job_id}/pause",
            headers=_headers(),
            json={"expected_version": 0},
        )
        assert paused.status_code == 404


def test_jobs_list_and_detail_hide_payload_checkpoint_and_owner() -> None:
    owner_id = uuid4()
    scheduler = _scheduler()
    secret_payload: dict[str, object] = {
        "query": "raw user text TOP_SECRET_PAYLOAD",
        "area": "weather",
        "freshness": "today",
    }
    job_id = _enqueue(scheduler, "redacted", payload=secret_payload)
    claimed = scheduler.claim("worker-1")
    assert claimed is not None and claimed[0].id == job_id
    scheduler.checkpoint(claimed[1], checkpoint_ref="checkpoint TOP_SECRET_REF")

    app = _app(owner_id, scheduler)
    with TestClient(app) as client:
        listing = client.get("/api/v1/jobs")
        detail = client.get(f"/api/v1/jobs/{job_id}")

    assert listing.status_code == 200
    items = listing.json()["items"]
    assert [item["id"] for item in items] == [job_id]
    assert detail.status_code == 200
    body = detail.json()
    assert body["id"] == job_id
    assert body["priority"] == "P2"
    assert body["state"] == "running"
    assert isinstance(body["version"], int)
    for forbidden in (
        "payload",
        "payload_ref",
        "checkpoint_ref",
        "owner_id",
    ):
        assert forbidden not in body
    assert "TOP_SECRET_PAYLOAD" not in detail.text
    assert "TOP_SECRET_REF" not in detail.text
    assert "TOP_SECRET_PAYLOAD" not in listing.text
    assert "TOP_SECRET_REF" not in listing.text


def test_pause_and_resume_validate_version_state_and_budget() -> None:
    owner_id = uuid4()
    scheduler = _scheduler()
    job_id = _enqueue(
        scheduler, "pause-resume", budget=JobBudget(max_tokens=10)
    )
    app = _app(owner_id, scheduler)
    with TestClient(app) as client:
        detail = client.get(f"/api/v1/jobs/{job_id}").json()
        version = detail["version"]
        paused = client.post(
            f"/api/v1/jobs/{job_id}/pause",
            headers=_headers(),
            json={"expected_version": version},
        )
        assert paused.status_code == 200
        assert paused.json()["state"] == "paused"
        assert paused.json()["paused_reason"] == "operator"

        stale = client.post(
            f"/api/v1/jobs/{job_id}/pause",
            headers=_headers(),
            json={"expected_version": version},
        )
        assert stale.status_code == 409

        new_version = paused.json()["version"]
        resumed = client.post(
            f"/api/v1/jobs/{job_id}/resume",
            headers=_headers(),
            json={
                "expected_version": new_version,
                "budget": {"max_tokens": 20},
            },
        )
        assert resumed.status_code == 200
        assert resumed.json()["state"] == "queued"
        assert resumed.json()["paused_reason"] is None

        stale_resume = client.post(
            f"/api/v1/jobs/{job_id}/resume",
            headers=_headers(),
            json={
                "expected_version": new_version,
                "budget": {"max_tokens": 30},
            },
        )
        assert stale_resume.status_code == 409

        running_scheduler = _scheduler()
        running_id = _enqueue(running_scheduler, "running-pause")
        claimed = running_scheduler.claim("worker-1")
        assert claimed is not None and claimed[0].id == running_id
        with TestClient(_app(owner_id, running_scheduler)) as running_client:
            running_pause = running_client.post(
                f"/api/v1/jobs/{running_id}/pause",
                headers=_headers(),
            )
        assert running_pause.status_code == 409

        budget_id = _enqueue(
            scheduler, "budget-pause", budget=JobBudget(max_tokens=10)
        )
        # Claim the budget job after pausing? There are queued jobs above; claim
        # until the budget job is leased.
        lease = None
        for worker in ("worker-2", "worker-3", "worker-4"):
            claimed = scheduler.claim(worker)
            if claimed is not None and claimed[0].id == budget_id:
                lease = claimed[1]
                break
        assert lease is not None
        scheduler.checkpoint(
            lease,
            checkpoint_ref="cp-budget",
            usage=JobUsage(tokens=10),
        )
        assert scheduler.get(budget_id).state is JobState.PAUSED
        budget_version = client.get(f"/api/v1/jobs/{budget_id}").json()["version"]
        no_budget = client.post(
            f"/api/v1/jobs/{budget_id}/resume",
            headers=_headers(),
            json={"expected_version": budget_version},
        )
        assert no_budget.status_code == 409
        with_budget = client.post(
            f"/api/v1/jobs/{budget_id}/resume",
            headers=_headers(),
            json={
                "expected_version": budget_version,
                "budget": {"max_tokens": 20},
            },
        )
        assert with_budget.status_code == 200
        assert with_budget.json()["state"] == "queued"


def test_cancellation_and_release_rules() -> None:
    owner_id = uuid4()
    scheduler = _scheduler()
    running_id = _enqueue(scheduler, "cancel-running")
    claimed = scheduler.claim("worker-1")
    assert claimed is not None and claimed[0].id == running_id

    app = _app(owner_id, scheduler)
    with TestClient(app) as client:
        cancelled = client.post(
            f"/api/v1/jobs/{running_id}/cancellation",
            headers=_headers(),
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["state"] == "cancel_pending"

        released = client.post(
            f"/api/v1/jobs/{running_id}/release",
            headers=_headers(),
        )
        assert released.status_code == 200
        assert released.json()["state"] == "cancelled"

        another_id = _enqueue(scheduler, "release-running")
        claimed = scheduler.claim("worker-2")
        assert claimed is not None and claimed[0].id == another_id
        release_running = client.post(
            f"/api/v1/jobs/{another_id}/release",
            headers=_headers(),
        )
        assert release_running.status_code == 409

        terminal_cancel = client.post(
            f"/api/v1/jobs/{running_id}/cancellation",
            headers=_headers(),
        )
        assert terminal_cancel.status_code == 409


def test_dead_letter_listing_and_retry() -> None:
    owner_id = uuid4()
    scheduler = _scheduler(max_attempts=1)
    dead_id = _enqueue(scheduler, "dead")
    claimed = scheduler.claim("worker-1")
    assert claimed is not None and claimed[0].id == dead_id
    dead = scheduler.fail(claimed[1], error_code="E_TEMP", retryable=True)
    assert dead.state is JobState.DEAD_LETTER

    queued_id = _enqueue(scheduler, "not-dead")
    app = _app(owner_id, scheduler)
    with TestClient(app) as client:
        listing = client.get("/api/v1/dead-letters")
        assert listing.status_code == 200
        items = listing.json()["items"]
        assert [item["id"] for item in items] == [dead_id]
        assert items[0]["last_error_code"] == "E_TEMP"
        assert items[0]["priority"] == "P2"

        retried = client.post(
            f"/api/v1/dead-letters/{dead_id}/retry",
            headers=_headers(),
        )
        assert retried.status_code == 200
        assert retried.json()["state"] == "queued"
        assert retried.json()["attempts"] == 0
        assert retried.json()["last_error_code"] is None

        not_dead = client.post(
            f"/api/v1/dead-letters/{queued_id}/retry",
            headers=_headers(),
        )
        assert not_dead.status_code == 409


def test_ops_diagnostics_and_metrics_include_scheduler_counts_only_when_set() -> None:
    owner_id = uuid4()
    scheduler = _scheduler()
    for index in range(3):
        _enqueue(scheduler, f"diag-{index}")
    claimed = scheduler.claim("worker-1")
    assert claimed is not None

    app_without = _app(owner_id, scheduler)
    app_without.state.job_scheduler = None
    app_without.state.job_repository = None
    with TestClient(app_without) as client:
        diagnostics = client.get("/api/v1/ops/diagnostics")
        metrics = client.get("/api/v1/ops/metrics")
    assert diagnostics.status_code == 200
    assert "scheduler" not in diagnostics.json()
    assert "pda_scheduler_jobs" not in metrics.text

    app_with = _app(owner_id, scheduler)
    with TestClient(app_with) as client:
        diagnostics = client.get("/api/v1/ops/diagnostics")
        metrics = client.get("/api/v1/ops/metrics")
    assert diagnostics.status_code == 200
    counts = diagnostics.json()["scheduler"]
    assert set(counts) == {
        "queued",
        "running",
        "paused",
        "retry_wait",
        "cancel_pending",
        "cancelled",
        "succeeded",
        "failed",
        "dead_letter",
    }
    assert counts["queued"] == 2
    assert counts["running"] == 1
    assert counts["succeeded"] == 0
    assert metrics.status_code == 200
    body = metrics.text
    for state in (
        "queued",
        "running",
        "paused",
        "retry_wait",
        "cancel_pending",
        "cancelled",
        "succeeded",
        "failed",
        "dead_letter",
    ):
        assert f'pda_scheduler_jobs{{state="{state}"}}' in body
    assert 'pda_scheduler_jobs{state="queued"} 2' in body
    assert 'pda_scheduler_jobs{state="running"} 1' in body
    assert "owner" not in body
    assert str(owner_id) not in body


def test_openapi_schema_includes_job_and_dead_letter_paths() -> None:
    with TestClient(create_app()) as client:
        schema = client.get("/api/v1/openapi.json").json()
    for path in (
        "/api/v1/jobs",
        "/api/v1/jobs/{job_id}",
        "/api/v1/jobs/{job_id}/pause",
        "/api/v1/jobs/{job_id}/resume",
        "/api/v1/jobs/{job_id}/cancellation",
        "/api/v1/jobs/{job_id}/release",
        "/api/v1/dead-letters",
        "/api/v1/dead-letters/{job_id}/retry",
    ):
        assert path in schema["paths"]
