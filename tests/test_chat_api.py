import asyncio
import logging
from pathlib import Path
from runpy import run_path
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_api.main import app, create_app
from pda_api.provider_service import ProviderAPISettings
from pda_api.providers import install_providers
from pda_persistence.chat import ChatUnavailable, TurnState, WorkerHealth
from pda_persistence.providers import InMemoryProviderStore
from pda_persistence.settings import ChatCipher
from pda_providers.request_queues import request_queue_for_source
from pda_request_queue import QueueConfig, RequestQueueFull


class _FakeDiagnostics:
    def __init__(
        self,
        health: WorkerHealth | None,
        *,
        counts: dict[TurnState, int] | None = None,
        unavailable: bool = False,
    ) -> None:
        self._health = health
        self._counts = counts or {}
        self._unavailable = unavailable

    async def worker_health(self) -> WorkerHealth:
        if self._unavailable or self._health is None:
            raise ChatUnavailable
        return self._health

    async def job_counts(self, owner_id: UUID) -> dict[TurnState, int]:
        if self._unavailable:
            raise ChatUnavailable
        return dict(self._counts)


class _FakeWakeup:
    def __init__(self, reachable: bool) -> None:
        self._reachable = reachable

    async def reachable(self) -> bool:
        return self._reachable

    async def signal(self) -> None:
        return None


def test_default_server_protects_chat_and_redacts_invalid_requests() -> None:
    with TestClient(app) as client:
        protected = client.get("/api/v1/conversations/active")
        invalid = client.post("/api/v1/turns", json={"text": "synthetic secret"})
        diagnostics = client.get("/api/v1/ops/diagnostics")
        metrics = client.get("/api/v1/ops/metrics")
        readiness = client.get("/health/ready")
        schema = client.get("/api/v1/openapi.json").json()

    assert protected.status_code == 401
    assert invalid.status_code == 401
    assert diagnostics.status_code == 401
    assert metrics.status_code == 401
    assert readiness.status_code == 503
    assert readiness.json() == {
        "status": "not_ready",
        "mode": "unavailable",
        "database": "unavailable",
        "worker": "unknown",
    }
    assert protected.headers["Cache-Control"] == "no-store"
    assert readiness.headers["Cache-Control"] == "no-store"
    assert set(protected.json()) == {"code", "message", "trace_id"}
    assert "synthetic secret" not in invalid.text
    assert schema["info"]["version"] == "1.0.0"
    assert "/api/v1/turns" in schema["paths"]
    assert "/health/ready" in schema["paths"]
    assert "/api/v1/ops/diagnostics" in schema["paths"]
    assert "/api/v1/ops/metrics" in schema["paths"]


def test_mutations_require_same_origin_and_redact_invalid_payload() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    origin = "http://testserver"
    with TestClient(create_app(authorize=authorize, origin=origin)) as client:
        request = {"text": {"secret": "synthetic private text"}}
        headers = {"Idempotency-Key": str(uuid4())}
        cross_origin = client.post("/api/v1/turns", json=request, headers=headers)
        invalid = client.post(
            "/api/v1/turns", json=request, headers={**headers, "Origin": origin}
        )

    assert cross_origin.status_code == 403
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_request"
    assert invalid.headers["X-Trace-Id"] == invalid.json()["trace_id"]
    assert "synthetic private text" not in invalid.text


def test_preview_app_readiness_stays_unavailable_while_liveness_ok() -> None:
    fixture = run_path(str(Path(__file__).with_name("local_chat_preview.py")))
    preview = fixture["create_preview_app"](create_app)
    with TestClient(preview, base_url="http://localhost:5173") as client:
        live = client.get("/health/live")
        ready = client.get("/health/ready")

    assert live.status_code == 200
    assert ready.status_code == 503
    assert ready.json() == {
        "status": "not_ready",
        "mode": "unavailable",
        "database": "unavailable",
        "worker": "unknown",
    }


@pytest.mark.parametrize(
    ("health", "unavailable", "redis_ok", "expected_status", "expected_body"),
    [
        (
            WorkerHealth(status="ready", heartbeat_age_seconds=1.5),
            False,
            True,
            200,
            {
                "status": "ok",
                "mode": "normal",
                "database": "ok",
                "worker": "ready",
            },
        ),
        (
            WorkerHealth(status="ready", heartbeat_age_seconds=2.0),
            False,
            False,
            200,
            {
                "status": "ok",
                "mode": "normal",
                "database": "ok",
                "worker": "ready",
            },
        ),
        (
            WorkerHealth(status="blocked", heartbeat_age_seconds=1.0),
            False,
            True,
            503,
            {
                "status": "not_ready",
                "mode": "degraded",
                "database": "ok",
                "worker": "blocked",
            },
        ),
        (
            WorkerHealth(status="ready", heartbeat_age_seconds=15.0),
            False,
            True,
            503,
            {
                "status": "not_ready",
                "mode": "degraded",
                "database": "ok",
                "worker": "stale",
            },
        ),
        (
            WorkerHealth(status=None, heartbeat_age_seconds=None),
            False,
            True,
            503,
            {
                "status": "not_ready",
                "mode": "degraded",
                "database": "ok",
                "worker": "missing",
            },
        ),
        (
            None,
            True,
            True,
            503,
            {
                "status": "not_ready",
                "mode": "unavailable",
                "database": "unavailable",
                "worker": "unknown",
            },
        ),
    ],
)
def test_readiness_reflects_database_and_worker_heartbeat_without_failing_on_redis(
    health: WorkerHealth | None,
    unavailable: bool,
    redis_ok: bool,
    expected_status: int,
    expected_body: dict[str, str],
) -> None:
    test_app = create_app()
    test_app.state.diagnostics = _FakeDiagnostics(health, unavailable=unavailable)
    test_app.state.wakeup = _FakeWakeup(redis_ok)

    with TestClient(test_app) as client:
        response = client.get("/health/ready")

    assert response.status_code == expected_status
    assert response.json() == expected_body
    assert response.headers["Cache-Control"] == "no-store"


def test_readiness_logs_degraded_reason_once_and_recovery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    test_app = create_app()
    test_app.state.diagnostics = _FakeDiagnostics(
        WorkerHealth(status="ready", heartbeat_age_seconds=16.0)
    )

    with (
        TestClient(test_app) as client,
        caplog.at_level(logging.INFO, logger="pda_api.main"),
    ):
        first = client.get("/health/ready")
        second = client.get("/health/ready")
        test_app.state.diagnostics = _FakeDiagnostics(
            WorkerHealth(status="ready", heartbeat_age_seconds=1.0)
        )
        recovered = client.get("/health/ready")
        test_app.state.diagnostics = _FakeDiagnostics(None)
        unavailable = client.get("/health/ready")

    assert first.status_code == 503
    assert second.status_code == 503
    assert recovered.status_code == 200
    assert unavailable.status_code == 503
    degraded = [
        record.getMessage()
        for record in caplog.records
        if "server_degraded" in record.getMessage()
    ]
    assert len(degraded) == 1
    assert "worker_state=stale" in degraded[0]
    assert "worker_status=ready" in degraded[0]
    assert "heartbeat_age_seconds=16.0" in degraded[0]
    assert any("server_ready" in record.getMessage() for record in caplog.records)
    assert any("server_unavailable" in record.getMessage() for record in caplog.records)


def test_authenticated_diagnostics_and_low_cardinality_metrics() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    test_app = create_app(authorize=authorize, origin="http://testserver")
    test_app.state.diagnostics = _FakeDiagnostics(
        WorkerHealth(status="ready", heartbeat_age_seconds=2.5),
        counts={"queued": 1, "running": 0, "succeeded": 3, "failed": 1},
    )
    test_app.state.wakeup = _FakeWakeup(False)

    with TestClient(test_app) as client:
        diagnostics = client.get("/api/v1/ops/diagnostics")
        metrics = client.get("/api/v1/ops/metrics")

    assert diagnostics.status_code == 200
    assert diagnostics.headers["Cache-Control"] == "no-store"
    assert diagnostics.json() == {
        "mode": "normal",
        "database": "ok",
        "redis_wakeup": "unavailable",
        "worker": {
            "status": "ready",
            "ready": True,
            "readiness_state": "ready",
            "heartbeat_age_seconds": 2.5,
        },
        "jobs": {
            "queued": 1,
            "running": 0,
            "succeeded": 3,
            "failed": 1,
            "cancelled": 0,
        },
        "slots": [],
    }
    assert metrics.status_code == 200
    assert metrics.headers["Cache-Control"] == "no-store"
    assert metrics.headers["content-type"].startswith("text/plain")
    body = metrics.text
    assert "pda_worker_ready 1" in body
    assert "pda_worker_heartbeat_age_seconds 2.5" in body
    assert "pda_redis_wakeup_reachable 0" in body
    assert 'pda_chat_jobs{state="queued"} 1' in body
    assert 'pda_chat_jobs{state="succeeded"} 3' in body
    assert 'pda_chat_jobs{state="failed"} 1' in body
    assert 'pda_chat_jobs{state="cancelled"} 0' in body
    assert str(owner_id) not in body


def test_ops_metrics_show_live_provider_queue_and_reload() -> None:
    async def run() -> None:
        owner_id = uuid4()

        async def authorize(_request: Request) -> UUID:
            return owner_id

        origin = "http://testserver"
        test_app = create_app(authorize=authorize, origin=origin)
        test_app.state.diagnostics = _FakeDiagnostics(
            WorkerHealth(status="ready", heartbeat_age_seconds=0)
        )
        store = InMemoryProviderStore(ChatCipher({1: b"q" * 32}, 1))
        install_providers(test_app, authorize=authorize, origin=origin, store=store)
        release = asyncio.Event()

        async def work() -> None:
            await release.wait()

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=test_app),
            base_url=origin,
            headers={"origin": origin},
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                json={
                    "provider_key": "local",
                    "endpoint": "https://llm.example.test/v1",
                    "queue": {"buffer_size": 1},
                },
            )
            assert created.status_code == 201
            provider_id = UUID(created.json()["id"])
            sample = f'{{provider_id="{provider_id}"}}'
            queue = request_queue_for_source(
                provider_id, QueueConfig(buffer_size=1), revision=1
            )

            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(queue.submit(work))
                tasks.create_task(queue.submit(work))
                await asyncio.sleep(0)
                with pytest.raises(RequestQueueFull):
                    await queue.submit(work)

                metrics = (await client.get("/api/v1/ops/metrics")).text
                assert f"ai_provider_queue_depth{sample} 1" in metrics
                assert f"ai_provider_inflight_slots{sample} 1" in metrics
                assert f"ai_provider_queue_rejected_total{sample} 1" in metrics
                assert "# TYPE decision_adapter_queue_depth gauge" in metrics

                updated = await client.patch(
                    f"/api/v1/providers/{provider_id}",
                    json={"queue": {"concurrency": 2, "buffer_size": 0}},
                )
                assert updated.status_code == 200
                assert (
                    request_queue_for_source(
                        provider_id, QueueConfig(buffer_size=1), revision=1
                    )
                    is queue
                )
                assert queue.config == QueueConfig(concurrency=2, buffer_size=0)
                metrics = (await client.get("/api/v1/ops/metrics")).text
                assert f"ai_provider_queue_depth{sample} 0" in metrics
                assert f"ai_provider_inflight_slots{sample} 2" in metrics
                assert f"ai_provider_queue_rejected_total{sample} 1" in metrics
                release.set()

            metrics = (await client.get("/api/v1/ops/metrics")).text
            assert f"ai_provider_inflight_slots{sample} 0" in metrics

    asyncio.run(asyncio.wait_for(run(), timeout=4))


def test_diagnostics_exposes_llm_slot_state_without_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    owner_id = uuid4()
    provider_id = uuid4()
    request_id = uuid4()

    class _Provider:
        id = provider_id
        provider_key = "compat-primary"
        capabilities = ("llm",)
        enabled = True

    class _ProviderStore:
        async def list_providers(self, owner: UUID) -> list[_Provider]:
            return [_Provider()]

        async def get_provider(self, owner: UUID, target: UUID) -> _Provider:
            return _Provider()

    slot_store = LLMSlotStore.initialize(
        tmp_path / str(provider_id), subscription_id=provider_id
    )
    with slot_store.locked() as slot:
        assert slot is not None
        assert slot.claim(request_id) == 1
        slot.mark_unknown(request_id, "timeout", expected_epoch=1)

    async def authorize(_request: Request) -> UUID:
        return owner_id

    test_app = create_app(authorize=authorize, origin="http://testserver")
    test_app.state.diagnostics = _FakeDiagnostics(
        WorkerHealth(status="blocked", heartbeat_age_seconds=1.0)
    )
    test_app.state.wakeup = _FakeWakeup(True)
    test_app.state.providers_store = _ProviderStore()
    test_app.state.providers_settings = ProviderAPISettings(slot_root=tmp_path)

    with (
        TestClient(test_app) as client,
        caplog.at_level(logging.WARNING, logger="pda_api.main"),
    ):
        response = client.get("/api/v1/ops/diagnostics")

    assert response.status_code == 200
    body = response.json()
    assert body["worker"]["status"] == "blocked"
    assert body["mode"] == "degraded"
    assert "server_degraded" in caplog.text
    assert "worker_state=blocked" in caplog.text
    assert f"{provider_id}:timeout" in caplog.text
    assert body["slots"] == [
        {
            "provider_id": str(provider_id),
            "lifecycle_state": "unknown",
            "request_id": str(request_id),
            "owner_epoch": 1,
            "unknown_reason": "timeout",
        }
    ]
    assert "sk-" not in response.text
