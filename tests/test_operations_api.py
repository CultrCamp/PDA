"""Tests for the read-only operations API and operational log ring buffer."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import insert

from pda_agent_runtime.provider_router import UsageRecord
from pda_api import server as server_module
from pda_api.main import create_app
from pda_api.providers import install_providers
from pda_logging import (
    KNOWN_LOG_COMPONENTS,
    OperationalLogRingBuffer,
    query_operational_logs,
)
from pda_logging.testing import make_envelope, make_trace
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.audit_read import (
    AuditReadUnavailable,
    PostgresAuditReader,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCreateRecord,
    UsagePolicyConfig,
)
from pda_persistence.schema import (
    auth_audit,
    notification_audit,
    owner,
    provider_audit,
    tool_audit,
)
from pda_persistence.settings import ChatCipher
from pda_providers.request_queues import (
    QueueStats,
    request_queue_for_source,
    snapshot_request_queues,
)
from pda_request_queue import QueueConfig, RequestQueueFull

ORIGIN = "http://testserver"
OPS_PATHS = (
    "/api/v1/ops/usage",
    "/api/v1/ops/providers",
    "/api/v1/ops/audit",
    "/api/v1/ops/audit/integrity",
    "/api/v1/ops/logs",
)


def _authorize(owner_id: UUID):
    async def authorize(_request: Request) -> UUID:
        return owner_id

    return authorize


def test_operations_endpoints_require_auth_and_disable_cache() -> None:
    with TestClient(create_app()) as client:
        for path in OPS_PATHS:
            response = client.get(path)
            assert response.status_code == 401
            assert response.headers["Cache-Control"] == "no-store"

    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        for path in OPS_PATHS:
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
        audit = client.get("/api/v1/ops/audit").json()
        assert audit["items"] == []
        assert audit["operational_log_unavailable"] is True
        assert audit["operational_log_source"] == "unavailable"
        logs = client.get("/api/v1/ops/logs").json()
        assert logs["items"] == []
        assert logs["unavailable"] is True
        assert logs["source"] == "unavailable"


def test_usage_and_provider_views_cover_quota_modes_and_queue_snapshot() -> None:
    async def run() -> None:
        owner_id = uuid4()
        origin = ORIGIN
        app = create_app(authorize=_authorize(owner_id), origin=origin)
        store = InMemoryProviderStore(ChatCipher({1: b"q" * 32}, 1))
        install_providers(app, authorize=_authorize(owner_id), origin=origin, store=store)

        def create(key: str, policy: UsagePolicyConfig):
            return store.create_provider(
                owner_id,
                ProviderCreateRecord(
                    provider_key=key,
                    adapter_type="openai_compatible",
                    endpoint=f"https://{key}.example.test/v1",
                    capabilities=["llm"],
                    capability_models={"llm": "model-1"},
                    api_key=None,
                    key_scope_hash=None,
                    timeout_seconds=30.0,
                    is_default=key == "unlimited",
                    enabled=True,
                    allow_fallback=False,
                    fallback_order=0,
                    usage_policy=policy,
                ),
            )

        unlimited = await create(
            "unlimited",
            UsagePolicyConfig(
                mode="unlimited",
                metric="tokens",
                window="day",
                currency="USD",
                version=4,
            ),
        )
        soft = await create(
            "soft",
            UsagePolicyConfig(
                mode="soft",
                metric="tokens",
                window="month",
                threshold=1000.0,
                currency="USD",
                version=2,
            ),
        )
        hard = await create(
            "hard",
            UsagePolicyConfig(
                mode="hard",
                metric="requests",
                window="day",
                threshold=2.0,
                currency="EUR",
                version=5,
            ),
        )

        def usage(
            provider_id: UUID,
            provider_key: str,
            *,
            tokens: int,
            measured: bool,
        ) -> UsageRecord:
            return UsageRecord(
                provider_id=provider_id,
                provider_key=provider_key,
                request_id=uuid4(),
                model="model-1",
                outcome="succeeded",
                error_code=None,
                prompt_tokens=tokens,
                completion_tokens=0,
                total_tokens=tokens,
                measured=measured,
                latency_ms=10,
                ttft_ms=5,
                estimated_cost=0.0,
                currency="USD",
                soft_limit_warning=False,
                occurred_at=datetime.now(UTC),
            )

        await store.record_usage(
            owner_id, usage(unlimited.id, "unlimited", tokens=50, measured=True)
        )
        await store.record_usage(
            owner_id, usage(soft.id, "soft", tokens=100, measured=True)
        )
        await store.record_usage(
            owner_id, usage(hard.id, "hard", tokens=10, measured=True)
        )

        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url=origin) as client:
            soft_ok = await client.get(
                f"/api/v1/ops/usage?provider_id={soft.id}"
            )
            assert soft_ok.status_code == 200
            soft_ok_body = soft_ok.json()
            quota = soft_ok_body["quotas"][0]
            assert quota["state"] == "ok"
            assert quota["window_usage"] == 100.0
            assert quota["remaining"] == 900.0
            assert quota["ratio"] == pytest.approx(0.1)
            assert quota["policy"] == {
                "mode": "soft",
                "metric": "tokens",
                "window": "month",
                "threshold": 1000.0,
                "currency": "USD",
                "version": 2,
            }
            assert soft_ok_body["summary"]["measured_tokens"] == 100
            assert soft_ok_body["summary"]["estimated_tokens"] == 0

            hard_ok = await client.get(f"/api/v1/ops/usage?provider_id={hard.id}")
            hard_quota = hard_ok.json()["quotas"][0]
            assert hard_quota["state"] == "ok"
            assert hard_quota["window_usage"] == 1.0
            assert hard_quota["remaining"] == 1.0
            assert hard_quota["ratio"] == pytest.approx(0.5)
            assert hard_quota["policy"]["version"] == 5
            assert hard_quota["policy"]["currency"] == "EUR"

            await store.record_usage(
                owner_id, usage(soft.id, "soft", tokens=950, measured=False)
            )
            await store.record_usage(
                owner_id, usage(hard.id, "hard", tokens=20, measured=True)
            )

            soft_warning = await client.get(
                f"/api/v1/ops/usage?provider_id={soft.id}"
            )
            soft_quota = soft_warning.json()["quotas"][0]
            assert soft_quota["state"] == "warning"
            assert soft_quota["window_usage"] == 1050.0
            assert soft_quota["remaining"] == 0.0
            assert soft_quota["ratio"] == pytest.approx(1.05)
            summary = soft_warning.json()["summary"]
            assert summary["measured_tokens"] == 100
            assert summary["estimated_tokens"] == 950
            assert summary["total_requests"] == 2

            hard_blocked = await client.get(
                f"/api/v1/ops/usage?provider_id={hard.id}"
            )
            hard_quota = hard_blocked.json()["quotas"][0]
            assert hard_quota["state"] == "blocked"
            assert hard_quota["window_usage"] == 2.0
            assert hard_quota["remaining"] == 0.0
            assert hard_quota["ratio"] == pytest.approx(1.0)

            unlimited_body = (
                await client.get(f"/api/v1/ops/usage?provider_id={unlimited.id}")
            ).json()
            unlimited_quota = unlimited_body["quotas"][0]
            assert unlimited_quota["state"] == "unlimited"
            assert unlimited_quota["remaining"] is None
            assert unlimited_quota["ratio"] is None
            assert unlimited_quota["window_usage"] == 50.0
            assert unlimited_quota["policy"]["version"] == 4

            all_usage = (await client.get("/api/v1/ops/usage")).json()
            assert len(all_usage["quotas"]) == 3
            assert all_usage["summary"]["total_requests"] == 5

            release = asyncio.Event()

            async def work() -> None:
                await release.wait()

            queue = request_queue_for_source(
                soft.id, QueueConfig(buffer_size=1), revision=1
            )
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(queue.submit(work))
                tasks.create_task(queue.submit(work))
                await asyncio.sleep(0)
                with pytest.raises(RequestQueueFull):
                    await queue.submit(work)
                providers_response = await client.get("/api/v1/ops/providers")
                assert providers_response.status_code == 200
                items = {
                    item["provider_key"]: item
                    for item in providers_response.json()["items"]
                }
                assert set(items) == {"unlimited", "soft", "hard"}
                soft_item = items["soft"]
                assert soft_item["id"] == str(soft.id)
                assert soft_item["enabled"] is True
                assert soft_item["queue"] == {
                    "depth": 1,
                    "inflight": 1,
                    "rejected": 1,
                }
                assert soft_item["slot"] == {
                    "provider_id": str(soft.id),
                    "lifecycle_state": "uninitialized",
                    "request_id": None,
                    "owner_epoch": 0,
                    "unknown_reason": None,
                }
                assert soft_item["quota"]["state"] == "warning"
                assert soft_item["quota"]["policy"]["version"] == 2
                assert soft_item["usage"]["measured_tokens"] == 100
                assert soft_item["usage"]["estimated_tokens"] == 950
                assert items["unlimited"]["queue"] == {
                    "depth": 0,
                    "inflight": 0,
                    "rejected": 0,
                }
                release.set()

            missing = await client.get(f"/api/v1/ops/providers?provider_id={uuid4()}")
            assert missing.status_code == 404

    asyncio.run(asyncio.wait_for(run(), timeout=10))


def test_snapshot_request_queues_reports_zero_for_unregistered_sources() -> None:
    async def run() -> None:
        provider_id = uuid4()
        assert snapshot_request_queues([provider_id])[provider_id] == QueueStats(
            depth=0, inflight=0, rejected=0
        )
        assert snapshot_request_queues() == {}

    asyncio.run(run())


def _populate_ring_buffer(buffer: OperationalLogRingBuffer) -> None:
    buffer.write(
        make_envelope(
            component="api",
            event="api.one",
            level="info",
            outcome="ok",
            trace=make_trace(trace_id="trace-1").to_dict(),
            fields={"safe": "a"},
        )
    )
    buffer.write(
        make_envelope(
            component="worker",
            event="worker.two",
            level="warning",
            outcome="failed",
            trace=make_trace(trace_id="trace-2").to_dict(),
        )
    )
    buffer.write(
        make_envelope(
            component="tool",
            event="tool.three",
            level="error",
            outcome="failed",
            trace=make_trace(trace_id="trace-1").to_dict(),
            fields={
                "password": "hunter2",
                "api_key": "sk-test-secret-1234567890",
                "safe": "ok",
            },
        )
    )
    buffer.write(
        make_envelope(
            component="api",
            event="api.four",
            level="warning",
            outcome="ok",
            trace=make_trace(trace_id="trace-3").to_dict(),
        )
    )
    buffer.write(
        make_envelope(
            component="chat",
            event="chat.five",
            level="info",
            outcome="ok",
            message=(
                "failed at /home/alice/private using "
                "https://example.com?token=abc"
            ),
            trace=make_trace(trace_id="trace-1").to_dict(),
            fields={"password": "hunter2"},
        )
    )


def test_logs_viewer_filters_paginates_and_never_leaks_raw_content(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    buffer = OperationalLogRingBuffer(maxlen=100)
    _populate_ring_buffer(buffer)
    app.state.operational_log_ring_buffer = buffer
    missing_path = tmp_path / "operational-missing.jsonl"
    app.state.operational_log_file = missing_path

    with TestClient(app, base_url=ORIGIN) as client:
        multi = client.get("/api/v1/ops/logs?component=api&component=tool")
        assert multi.status_code == 200
        body = multi.json()
        assert body["source"] == "ring_buffer"
        assert body["unavailable"] is False
        assert body["components"] == ["api", "tool"]
        assert body["known_components"] == list(KNOWN_LOG_COMPONENTS)
        assert [item["event"] for item in body["items"]] == [
            "api.four",
            "tool.three",
            "api.one",
        ]

        comma = client.get("/api/v1/ops/logs?components=api,tool")
        assert [item["event"] for item in comma.json()["items"]] == [
            "api.four",
            "tool.three",
            "api.one",
        ]

        empty = client.get("/api/v1/ops/logs").json()
        assert empty["components"] == []
        assert [item["event"] for item in empty["items"]] == [
            "chat.five",
            "api.four",
            "tool.three",
            "worker.two",
            "api.one",
        ]

        error_level = client.get("/api/v1/ops/logs?level=error").json()
        assert [item["event"] for item in error_level["items"]] == ["tool.three"]

        failed = client.get("/api/v1/ops/logs?outcome=failed").json()
        assert [item["event"] for item in failed["items"]] == [
            "tool.three",
            "worker.two",
        ]

        traced = client.get("/api/v1/ops/logs?trace_id=trace-1").json()
        assert [item["event"] for item in traced["items"]] == [
            "chat.five",
            "tool.three",
            "api.one",
        ]

        first_page = client.get("/api/v1/ops/logs?limit=2").json()
        assert [item["event"] for item in first_page["items"]] == [
            "chat.five",
            "api.four",
        ]
        assert first_page["next_cursor"] == 2
        second_page = client.get("/api/v1/ops/logs?limit=2&cursor=2").json()
        assert [item["event"] for item in second_page["items"]] == [
            "tool.three",
            "worker.two",
        ]
        assert second_page["next_cursor"] == 4
        last_page = client.get("/api/v1/ops/logs?limit=2&cursor=4").json()
        assert [item["event"] for item in last_page["items"]] == ["api.one"]
        assert last_page["next_cursor"] is None

        assert client.get("/api/v1/ops/logs?component=API").status_code == 422
        assert client.get("/api/v1/ops/logs?component=unknown").status_code == 422
        assert client.get("/api/v1/ops/logs?level=loud").status_code == 422
        assert client.get("/api/v1/ops/logs?component=api,unknown").status_code == 422

        serialized = json.dumps(
            [
                multi.json(),
                empty,
                error_level,
                failed,
                traced,
                first_page,
                second_page,
                last_page,
            ]
        )
        for secret in (
            "hunter2",
            "sk-test-secret-1234567890",
            "/home/alice",
            "token=abc",
            str(missing_path),
        ):
            assert secret not in serialized


def test_logs_viewer_prefers_ring_buffer_for_console_file_and_reads_jsonl(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    buffer = OperationalLogRingBuffer(maxlen=10)
    buffer.write(
        make_envelope(
            component="api",
            event="ring.event",
            trace=make_trace(trace_id="trace-ring").to_dict(),
        )
    )
    console_file = tmp_path / "server.log"
    console_file.write_text(
        "[2026-12-31T00:00:00Z] INFO api CONSOLE_SECRET_LINE\n", encoding="utf-8"
    )
    app.state.operational_log_ring_buffer = buffer
    app.state.operational_log_file = console_file

    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get("/api/v1/ops/logs")
        assert response.status_code == 200
        body = response.json()
        assert body["source"] == "ring_buffer"
        assert [item["event"] for item in body["items"]] == ["ring.event"]
        assert "CONSOLE_SECRET_LINE" not in response.text
        assert str(console_file) not in response.text

    jsonl_app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    jsonl_file = tmp_path / "operational.jsonl"
    lines = [
        make_envelope(
            component="api",
            event="file.one",
            trace=make_trace(trace_id="trace-file").to_dict(),
            fields={"password": "hunter2", "safe": "ok"},
        ).to_json(),
        make_envelope(
            component="worker",
            event="file.two",
            trace=make_trace(trace_id="trace-file").to_dict(),
        ).to_json(),
    ]
    jsonl_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    jsonl_app.state.operational_log_file = jsonl_file

    with TestClient(jsonl_app, base_url=ORIGIN) as client:
        response = client.get("/api/v1/ops/logs?component=api")
        assert response.status_code == 200
        body = response.json()
        assert body["source"] == "jsonl_file"
        assert [item["event"] for item in body["items"]] == ["file.one"]
        assert "password" not in body["items"][0]["fields"]
        assert "hunter2" not in response.text
        assert str(jsonl_file) not in response.text

    result = query_operational_logs(
        ring_buffer=buffer,
        components=["api"],
        limit=500,
    )
    assert result.source == "ring_buffer"
    assert result.unavailable is False
    assert result.components == ["api"]


def test_server_logging_config_wires_process_ring_buffer() -> None:
    bootstrap = server_module._bootstrap_logging_runtime_config()
    assert server_module._OPERATIONAL_LOG_RING_BUFFER in bootstrap.extra_sinks


def test_audit_correlation_falls_back_to_ring_buffer_for_console_file(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    buffer = OperationalLogRingBuffer(maxlen=10)
    buffer.write(
        make_envelope(
            component="api",
            event="api.correlated",
            trace=make_trace(trace_id="trace-console").to_dict(),
        )
    )
    console_file = tmp_path / "server.log"
    console_file.write_text(
        "[2026-12-31T00:00:00Z] INFO api CONSOLE_SECRET_LINE\n", encoding="utf-8"
    )
    app.state.operational_log_ring_buffer = buffer
    app.state.operational_log_file = console_file

    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get("/api/v1/ops/audit?trace_id=trace-console")
        assert response.status_code == 200
        body = response.json()
        assert body["operational_log_source"] == "ring_buffer"
        assert body["operational_log_unavailable"] is False
        assert [event["event"] for event in body["operational_events"]] == [
            "api.correlated"
        ]
        assert "CONSOLE_SECRET_LINE" not in response.text
        assert str(console_file) not in response.text


class _UnavailableAuditReader:
    async def query_audit_entries(self, **kwargs: object) -> list[object]:
        del kwargs
        raise AuditReadUnavailable("audit tables are unavailable")

    async def list_recent(self, **kwargs: object) -> list[object]:
        del kwargs
        raise AuditReadUnavailable("audit tables are unavailable")


def test_audit_view_returns_503_when_audit_reader_is_unavailable() -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    app.state.audit_reader = _UnavailableAuditReader()
    with TestClient(app, base_url=ORIGIN) as client:
        for path in (
            "/api/v1/ops/audit",
            "/api/v1/ops/audit?trace_id=trace-1",
        ):
            response = client.get(path)
            assert response.status_code == 503
            body = response.json()
            assert body["code"] == "audit_unavailable"
            assert body["message"]
            assert body["trace_id"]
            assert response.headers["Cache-Control"] == "no-store"


def test_audit_view_queries_pglite_tables_with_owner_isolation(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_audit_view(postgres_dsn))


async def _exercise_audit_view(dsn: str) -> None:
    await apply_migrations(dsn, Path("migrations"))
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    owner_id = uuid4()
    other_owner = uuid4()
    trace_id = uuid4()
    job_id = uuid4()
    request_id = uuid4()
    tool_call_id = uuid4()
    base = datetime(2026, 12, 31, tzinfo=UTC)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(auth_audit).values(
                    event="auth.login",
                    outcome="ok",
                    trace_id=trace_id,
                    occurred_at=base,
                    actor_id=owner_id,
                    target_id="session:1",
                    status_code=200,
                    error_code=None,
                    reason=None,
                )
            )
            await session.execute(
                insert(auth_audit).values(
                    event="auth.failed",
                    outcome="denied",
                    trace_id=trace_id,
                    occurred_at=base + timedelta(seconds=1),
                    actor_id=None,
                    target_id="session:null",
                    status_code=401,
                    error_code="invalid",
                    reason="unauthenticated",
                )
            )
            await session.execute(
                insert(auth_audit).values(
                    event="auth.login",
                    outcome="ok",
                    trace_id=trace_id,
                    occurred_at=base + timedelta(seconds=2),
                    actor_id=other_owner,
                    target_id="session:other",
                    status_code=200,
                    error_code=None,
                    reason=None,
                )
            )
            provider_event_id = uuid4()
            await session.execute(
                insert(provider_audit).values(
                    event_id=provider_event_id,
                    owner_id=owner_id,
                    provider_id=None,
                    action="provider.created",
                    occurred_at=base + timedelta(seconds=3),
                    record={
                        "schema_version": "1",
                        "event_id": str(provider_event_id),
                        "occurred_at": (base + timedelta(seconds=3)).isoformat(),
                        "actor_id": str(owner_id),
                        "provider_id": None,
                        "action": "provider.created",
                        "outcome": "succeeded",
                        "error_code": None,
                        "trace_id": str(trace_id),
                        "metadata": {
                            "endpoint": "https://secret.example.test/v1?token=SECRET",
                            "capabilities": "llm",
                            "request_id": str(request_id),
                        },
                    },
                )
            )
            tool_event_id = uuid4()
            await session.execute(
                insert(tool_audit).values(
                    event_id=tool_event_id,
                    call_id=None,
                    owner_id=owner_id,
                    event="succeeded",
                    record={
                        "schema_version": 2,
                        "event_id": str(tool_event_id),
                        "call_id": None,
                        "trace": {
                            "correlation_id": str(trace_id),
                            "request_id": str(request_id),
                            "job_id": str(job_id),
                            "tool_call_id": str(tool_call_id),
                        },
                        "owner_id": str(owner_id),
                        "actor_id": str(owner_id),
                        "session_id": None,
                        "mode": "enforce",
                        "tool_id": "server.status",
                        "resource_hash": None,
                        "arguments_hash": None,
                        "policy_version": 7,
                        "event": "succeeded",
                        "code": "ok",
                        "at": (base + timedelta(seconds=4)).timestamp(),
                        "namespace": "tool",
                        "role": "owner",
                        "source": "user",
                        "metadata": {
                            "usage": {"tokens": 5},
                            "endpoint": "https://secret.example.test/v1",
                            "detail": "SECRET tool detail",
                        },
                    },
                )
            )
            notification_event_id = uuid4()
            await session.execute(
                insert(notification_audit).values(
                    event_id=notification_event_id,
                    owner_id=owner_id,
                    action="channel.updated",
                    occurred_at=base + timedelta(seconds=5),
                    record={
                        "schema_version": "1",
                        "channel": "smtp",
                        "kind": "smtp",
                        "notification_id": "notif-1",
                        "detail": "SECRET notification detail",
                        "outcome": "ok",
                        "trace_id": str(trace_id),
                        "metadata": {
                            "endpoint": "https://secret.example.test/v1",
                        },
                    },
                )
            )

        other_reader = PostgresAuditReader(sessions, other_owner)
        other_recent = await other_reader.list_recent(limit=50)
        assert [entry.record.domain for entry in other_recent] == ["auth"]
        assert other_recent[0].record.object_ref == "session:other"

        app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
        app.state.audit_sessions = sessions
        buffer = OperationalLogRingBuffer(maxlen=10)
        buffer.write(
            make_envelope(
                component="api",
                event="api.trace",
                trace=make_trace(
                    trace_id=str(trace_id),
                    job_id=str(job_id),
                    request_id=str(request_id),
                    tool_call_id=str(tool_call_id),
                ).to_dict(),
            )
        )
        buffer.write(
            make_envelope(
                component="api",
                event="api.other",
                trace=make_trace(trace_id=str(uuid4())).to_dict(),
            )
        )
        app.state.operational_log_ring_buffer = buffer

        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            recent = await client.get("/api/v1/ops/audit?limit=50")
            assert recent.status_code == 200
            recent_body = recent.json()
            assert recent_body["operational_log_unavailable"] is False
            assert recent_body["operational_log_source"] == "ring_buffer"
            items = recent_body["items"]
            assert sorted(item["domain"] for item in items) == [
                "auth",
                "notification",
                "provider",
                "tool",
            ]
            assert [item["occurred_at"] for item in items] == sorted(
                [item["occurred_at"] for item in items], reverse=True
            )
            for item in items:
                assert "endpoint" not in item["metadata"]
                assert "detail" not in item["metadata"]
            recent_text = recent.text
            for secret in (
                "SECRET",
                "secret.example.test",
                "notification detail",
                "tool detail",
            ):
                assert secret not in recent_text

            auth_only = (await client.get("/api/v1/ops/audit?domain=auth")).json()
            assert len(auth_only["items"]) == 1
            auth_item = auth_only["items"][0]
            assert auth_item["domain"] == "auth"
            assert auth_item["action"] == "auth.login"
            assert auth_item["actor_scope"] == "owner"
            assert auth_item["outcome"] == "ok"
            assert auth_item["metadata"]["status_code"] == 200

            ok_only = (await client.get("/api/v1/ops/audit?outcome=ok")).json()
            assert sorted(item["domain"] for item in ok_only["items"]) == [
                "auth",
                "notification",
            ]

            correlated = await client.get(
                f"/api/v1/ops/audit?trace_id={trace_id}&limit=50"
            )
            assert correlated.status_code == 200
            correlated_body = correlated.json()
            assert sorted(
                item["domain"] for item in correlated_body["items"]
            ) == ["auth", "notification", "provider", "tool"]
            assert all(
                item["trace_id"] == str(trace_id)
                for item in correlated_body["items"]
            )
            assert correlated_body["operational_log_source"] == "ring_buffer"
            assert correlated_body["operational_log_unavailable"] is False
            assert [
                event["event"]
                for event in correlated_body["operational_events"]
            ] == ["api.trace"]

            by_job = (
                await client.get(f"/api/v1/ops/audit?job_id={job_id}")
            ).json()
            assert [item["domain"] for item in by_job["items"]] == ["tool"]

            by_request = (
                await client.get(f"/api/v1/ops/audit?request_id={request_id}")
            ).json()
            assert sorted(item["domain"] for item in by_request["items"]) == [
                "provider",
                "tool",
            ]

            by_tool_call = (
                await client.get(
                    f"/api/v1/ops/audit?tool_call_id={tool_call_id}"
                )
            ).json()
            assert [item["domain"] for item in by_tool_call["items"]] == ["tool"]

            other_app = create_app(
                authorize=_authorize(other_owner), origin=ORIGIN
            )
            other_app.state.audit_sessions = sessions
            other_transport = httpx2.ASGITransport(app=other_app)
            async with httpx2.AsyncClient(
                transport=other_transport, base_url=ORIGIN
            ) as other_client:
                other_response = await other_client.get("/api/v1/ops/audit")
                assert other_response.status_code == 200
                other_items = other_response.json()["items"]
                assert [item["domain"] for item in other_items] == ["auth"]
                assert other_items[0]["object_ref"] == "session:other"
    finally:
        await engine.dispose()


def test_audit_view_orders_tool_audit_rows_by_record_timestamp(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_tool_audit_ordering(postgres_dsn))


async def _exercise_tool_audit_ordering(dsn: str) -> None:
    await apply_migrations(dsn, Path("migrations"))
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    owner_id = uuid4()
    trace_id = uuid4()
    base = datetime(2026, 12, 31, tzinfo=UTC)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            for index in range(6):
                event_id = uuid4()
                await session.execute(
                    insert(tool_audit).values(
                        event_id=event_id,
                        call_id=None,
                        owner_id=owner_id,
                        event="succeeded",
                        record={
                            "schema_version": 2,
                            "event_id": str(event_id),
                            "call_id": None,
                            "trace": {
                                "correlation_id": str(trace_id),
                                "request_id": None,
                                "job_id": None,
                                "tool_call_id": None,
                            },
                            "owner_id": str(owner_id),
                            "actor_id": str(owner_id),
                            "session_id": None,
                            "mode": "enforce",
                            "tool_id": f"tool.{index}",
                            "resource_hash": None,
                            "arguments_hash": None,
                            "policy_version": 1,
                            "event": "succeeded",
                            "code": "ok",
                            "at": (base + timedelta(seconds=index)).timestamp(),
                            "namespace": "tool",
                            "role": "owner",
                            "source": "user",
                            "metadata": {},
                        },
                    )
                )

        reader = PostgresAuditReader(sessions, owner_id)
        recent = await reader.list_recent(domains=["tool"], limit=3)
        assert [entry.record.action for entry in recent] == [
            "tool.5",
            "tool.4",
            "tool.3",
        ]
        assert [entry.occurred_at for entry in recent] == sorted(
            [entry.occurred_at for entry in recent], reverse=True
        )

        correlated = await reader.query_audit_entries(
            trace_id=str(trace_id),
            domains=["tool"],
            limit=3,
        )
        assert [entry.record.action for entry in correlated] == [
            "tool.5",
            "tool.4",
            "tool.3",
        ]
    finally:
        await engine.dispose()


def test_ops_usage_reports_audio_units_pricing_versions_and_window() -> None:
    from pda_api.speech_usage import SpeechUsageRecord

    async def run() -> None:
        owner_id = uuid4()
        app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
        store = InMemoryProviderStore(ChatCipher({1: b"q" * 32}, 1))
        install_providers(
            app, authorize=_authorize(owner_id), origin=ORIGIN, store=store
        )
        provider = await store.create_provider(
            owner_id,
            ProviderCreateRecord(
                provider_key="speech",
                adapter_type="openai_compatible",
                endpoint="https://speech.example.test/v1",
                capabilities=["tts"],
                capability_models={"tts": "tts-1"},
                api_key=None,
                key_scope_hash=None,
                timeout_seconds=30.0,
                is_default=False,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(
                    mode="soft",
                    metric="audio_seconds",
                    window="day",
                    threshold=10.0,
                    currency="USD",
                    version=6,
                ),
            ),
        )
        await store.record_usage(
            owner_id,
            SpeechUsageRecord(
                provider_id=provider.id,
                provider_key="speech",
                request_id=uuid4(),
                model="tts-1",
                outcome="succeeded",
                error_code=None,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                measured=True,
                latency_ms=12,
                ttft_ms=4,
                estimated_cost=None,
                currency="USD",
                soft_limit_warning=False,
                occurred_at=datetime.now(UTC),
                pricing_version=6,
                unit="audio_seconds",
                audio_seconds=4.0,
            ),
        )
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            response = await client.get(f"/api/v1/ops/usage?provider_id={provider.id}")
            assert response.status_code == 200
            body = response.json()
        summary = body["summary"]
        assert summary["measured_audio_seconds"] == 4.0
        assert summary["estimated_audio_seconds"] == 0.0
        assert summary["pricing_versions"] == [6]
        entry = summary["recent"][0]
        assert entry["unit"] == "audio_seconds"
        assert entry["audio_seconds"] == 4.0
        assert entry["pricing_version"] == 6
        quota = body["quotas"][0]
        assert quota["state"] == "ok"
        assert quota["window_usage"] == 4.0
        assert quota["remaining"] == 6.0
        assert quota["policy"]["metric"] == "audio_seconds"
        assert quota["policy"]["version"] == 6

    asyncio.run(asyncio.wait_for(run(), timeout=10))
