"""Observability metrics registry, wiring, and Grafana dashboard contract (#41)."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.provider_router import (
    PolicyLLMRouter,
    ProviderRoute,
    UsagePolicy,
    compute_key_scope_hash,
)
from pda_api.main import create_app
from pda_api.speech_usage import record_speech_usage
from pda_api.voice_providers import SpeechProviderTarget
from pda_logging import metric_names, render_metrics, reset_metrics
from pda_logging.metrics import MetricsRegistry, safe_label_value
from pda_persistence.chat import WorkerHealth
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCreateRecord,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher
from pda_providers.llm import LLMUsage
from test_chat_api import _FakeDiagnostics, _FakeWakeup
from test_gateway_routing_and_slot import _make_request, _UsageMockProvider

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "deploy" / "grafana" / "pda-operations-dashboard.json"

# Metric families rendered directly by existing renderers or the emergency
# gauges in apps/api/src/pda_api/main.py rather than the shared registry.
STATIC_METRICS = {
    "pda_worker_ready",
    "pda_worker_heartbeat_age_seconds",
    "pda_redis_wakeup_reachable",
    "pda_chat_jobs",
    "pda_scheduler_jobs",
    "pda_http_requests_total",
    "pda_http_request_duration_seconds",
    "pda_worker_turns_total",
    "pda_worker_turn_duration_seconds",
    "ai_provider_queue_depth",
    "ai_provider_queue_rejected_total",
    "ai_provider_inflight_slots",
    "decision_adapter_requests_total",
    "decision_adapter_latency_ms",
    "decision_adapter_circuit_state",
    "decision_adapter_fallback_total",
    "decision_adapter_queue_depth",
    "decision_adapter_queue_rejected_total",
    "decision_adapter_inflight_slots",
    "pda_emergency_mode",
    "pda_emergency_writable",
    "pda_emergency_journal_available",
    "pda_emergency_journal_sequence",
    "pda_emergency_snapshot_version",
    "pda_emergency_snapshot_age_seconds",
    "pda_emergency_replay_conflicts",
    "pda_emergency_replay_unknown_effects",
}

HIGH_CARDINALITY_LABELS = {
    "request_id",
    "trace_id",
    "turn_id",
    "job_id",
    "user_id",
    "tool_call_id",
    "session_id",
    "email",
    "url",
    "token",
}


def test_metrics_registry_renders_bounded_labels_deterministically() -> None:
    registry = MetricsRegistry()
    counter = registry.counter("pda_probe_total", "Probe counter.")
    summary = registry.summary("pda_probe_seconds", "Probe summary.")
    gauge = registry.gauge("pda_probe_gauge", "Probe gauge.")

    counter.inc({"provider_key": "primary", "outcome": "ok"})
    counter.inc({"provider_key": "primary", "outcome": "ok"})
    counter.inc({"provider_key": "user@example.com secret text", "outcome": "ok"})
    counter.inc({"provider_key": "x" * 80, "outcome": "ok"})
    summary.observe({"provider_key": "primary"}, 1.5)
    gauge.set({"mode": "normal"}, 1)

    rendered = registry.render()
    assert (
        'pda_probe_total{outcome="ok",provider_key="primary"} 2' in rendered
    )
    assert 'provider_key="other"' in rendered
    assert "user@example.com" not in rendered
    assert "x" * 80 not in rendered
    assert "pda_probe_seconds_sum{provider_key=\"primary\"} 1.5" in rendered
    assert 'pda_probe_seconds_count{provider_key="primary"} 1' in rendered
    assert 'pda_probe_gauge{mode="normal"} 1' in rendered
    assert rendered.index("# HELP pda_probe_gauge") < rendered.index(
        "# HELP pda_probe_seconds"
    )
    assert safe_label_value("rate_limited") == "rate_limited"
    assert safe_label_value("bad value") == "other"
    assert safe_label_value(None) == "other"
    assert safe_label_value(True) == "true"


def test_llm_router_records_low_cardinality_prometheus_metrics(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        reset_metrics()
        provider_id = uuid4()
        gateway = LLMGateway(
            _UsageMockProvider(
                model="m-primary",
                deltas=("hello",),
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            ),
            slot_store=LLMSlotStore.initialize(
                tmp_path / "slot", subscription_id=provider_id
            ),
            timeout_seconds=2,
        )
        router = PolicyLLMRouter(
            [
                ProviderRoute(
                    provider_id=provider_id,
                    provider_key="primary",
                    model="m-primary",
                    key_scope_hash=compute_key_scope_hash(
                        "https://a.example.test/v1", "key-a"
                    ),
                    gateway=gateway,
                    policy=UsagePolicy(mode="unlimited", version=2),
                )
            ],
            usage_recorder=lambda _record: None,
        )
        request = _make_request("m-primary")
        events = [event async for event in router.stream(request)]
        assert events

        rendered = render_metrics()
        assert (
            'pda_llm_requests_total{outcome="ok",provider_key="primary",'
            'reason="none"} 1' in rendered
        )
        assert (
            'pda_llm_tokens_by_kind_total{kind="input",provider_key="primary"} 10'
            in rendered
        )
        assert (
            'pda_llm_tokens_by_kind_total{kind="output",provider_key="primary"} 5'
            in rendered
        )
        assert 'pda_llm_ttft_seconds_count{provider_key="primary"} 1' in rendered
        assert 'pda_llm_duration_seconds_count{provider_key="primary"} 1' in rendered
        assert (
            'pda_llm_output_tokens_per_second_count{provider_key="primary"} 1'
            in rendered
        )
        assert str(request.request_id) not in rendered
        assert "hello" not in rendered

    asyncio.run(run())


def test_speech_usage_records_metrics_and_ledger() -> None:
    async def run() -> None:
        reset_metrics()
        owner_id = uuid4()
        app = FastAPI()
        store = InMemoryProviderStore(ChatCipher({1: b"k" * 32}, 1))
        app.state.providers_store = store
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
                    version=3,
                ),
            ),
        )
        target = SpeechProviderTarget(
            provider=cast(Any, object()),
            adapter_type="openai_compatible",
            model="tts-1",
            voice=None,
            character=None,
            provider_id=provider.id,
            provider_key="speech",
            pricing_version=3,
            soft_limit_warning=False,
            currency="USD",
        )
        recorded = await record_speech_usage(
            app,
            owner_id,
            capability="tts",
            target=target,
            outcome="succeeded",
            error_code=None,
            audio_seconds=1.5,
            measured=True,
            latency_ms=120,
            ttft_ms=40,
        )
        assert recorded is True
        rendered = render_metrics()
        assert (
            'pda_speech_requests_total{capability="tts",outcome="succeeded"} 1'
            in rendered
        )
        assert (
            'pda_speech_audio_seconds_total{capability="tts",measured="true"} 1.5'
            in rendered
        )
        assert 'pda_speech_duration_seconds_count{capability="tts"} 1' in rendered
        assert 'pda_speech_ttft_seconds_count{capability="tts"} 1' in rendered
        summary = await store.usage_summary(owner_id)
        assert summary.measured_audio_seconds == 1.5
        assert summary.pricing_versions == [3]
        entry = summary.recent[0]
        assert entry.unit == "audio_seconds"
        assert entry.audio_seconds == 1.5
        assert entry.pricing_version == 3

    asyncio.run(run())


def test_monitoring_check_records_low_cardinality_metrics() -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    from pda_mcp.sources.config import Target
    from pda_mcp.sources.monitoring import monitor

    reset_metrics()
    target = Target(
        endpoint="tcp://node.example:25",
        address="192.0.2.1",
        timeout=1.0,
        token=None,
        options={},
    )
    writer = MagicMock(wait_closed=AsyncMock())
    with patch("asyncio.open_connection", return_value=(None, writer)):
        assert asyncio.run(monitor("tcp", target)) == {"connected": True}
    rendered = render_metrics()
    assert 'pda_monitoring_checks_total{outcome="ok",source="tcp"} 1' in rendered
    assert 'pda_monitoring_check_duration_seconds_count{source="tcp"} 1' in rendered

    with (
        patch("asyncio.open_connection", side_effect=OSError("boom")),
        pytest.raises(OSError),
    ):
        asyncio.run(monitor("tcp", target))
    assert (
        'pda_monitoring_checks_total{outcome="failed",source="tcp"} 1'
        in render_metrics()
    )

    alertmanager = Target(
        endpoint="https://am.example",
        address="192.0.2.1",
        timeout=1.0,
        token=None,
        options={},
    )
    with patch(
        "pda_mcp.sources.monitoring._service",
        new=AsyncMock(return_value={"states": {"active": 2}}),
    ):
        assert asyncio.run(monitor("alertmanager", alertmanager)) == {
            "states": {"active": 2}
        }
    assert (
        'pda_monitoring_states{source="alertmanager",state="active"} 2'
        in render_metrics()
    )


def test_ops_metrics_endpoint_includes_observability_and_emergency_metrics() -> None:
    # Importing the instrumented modules registers their metric families.
    import pda_mcp.sources.monitoring  # noqa: F401
    import pda_notifications.push
    import pda_notifications.worker  # noqa: F401
    import pda_worker.chat
    import pda_worker.chat_tools  # noqa: F401

    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin="http://testserver")
    app.state.diagnostics = _FakeDiagnostics(
        WorkerHealth(status="ready", heartbeat_age_seconds=1.0),
        counts={"queued": 1},
    )
    app.state.wakeup = _FakeWakeup(False)

    with TestClient(app) as client:
        response = client.get("/api/v1/ops/metrics")

    assert response.status_code == 200
    body = response.text
    for name in (
        "pda_llm_requests_total",
        "pda_llm_ttft_seconds",
        "pda_speech_requests_total",
        "pda_speech_audio_seconds_total",
        "pda_tool_calls_total",
        "pda_tool_permission_filter_total",
        "pda_memory_recalls_total",
        "pda_notification_deliveries_total",
        "pda_monitoring_checks_total",
        "pda_monitoring_states",
        "pda_emergency_mode",
        "pda_emergency_writable",
        "pda_emergency_journal_available",
    ):
        assert name in body, name
    assert 'pda_emergency_mode{mode="normal"} 1' in body
    assert "pda_emergency_writable 0" in body
    assert "pda_emergency_journal_available 0" in body
    assert str(owner_id) not in body


def test_grafana_dashboard_uses_exposed_low_cardinality_metrics() -> None:
    import pda_agent_runtime.provider_router  # noqa: F401
    import pda_api.speech_usage  # noqa: F401
    import pda_mcp.sources.monitoring  # noqa: F401
    import pda_notifications.push
    import pda_notifications.worker  # noqa: F401
    import pda_worker.chat
    import pda_worker.chat_tools  # noqa: F401

    exposed = set(metric_names()) | STATIC_METRICS
    dashboard = DASHBOARD.read_text(encoding="utf-8")
    data = json.loads(dashboard)
    assert data["title"] == "PDA Operations"
    assert data["panels"]

    identifiers = set(
        re.findall(r"\b(?:pda|ai_provider|decision_adapter)_[a-z0-9_]+", dashboard)
    )
    assert identifiers
    for identifier in identifiers:
        base = identifier
        for suffix in ("_sum", "_count", "_bucket"):
            base = base.removesuffix(suffix)
        assert base in exposed, identifier

    group_labels = set(
        re.findall(r"by\s*\(([^)]*)\)", dashboard)
    )
    for group in group_labels:
        for label in group.split(","):
            assert label.strip() not in HIGH_CARDINALITY_LABELS, group
    assert "user@example.com" not in dashboard
