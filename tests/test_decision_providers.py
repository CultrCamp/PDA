"""Decision provider adapter contract tests (issue #98, ADR-022)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

from pda_decision_providers.client import DecisionClient
from pda_decision_providers.config import (
    AuthConfig,
    AuthType,
    CircuitBreakerConfig,
    EvaluateMode,
    FallbackConfig,
    FallbackStrategy,
    RestDecisionProviderConfig,
    RetryConfig,
    TypesafeSystemOneProviderConfig,
)
from pda_decision_providers.errors import (
    DecisionErrorCode,
    DecisionInvalidInput,
    DecisionProviderUnavailable,
    DecisionQueueFull,
    DecisionUnauthorized,
)
from pda_decision_providers.metrics import DecisionMetrics, process_decision_metrics
from pda_decision_providers.model import (
    CanonicalDecisionRequest,
    DecisionOutcome,
    DecisionSubject,
    DecisionTarget,
)
from pda_decision_providers.rest import RestDecisionProvider
from pda_decision_providers.systemone import TypesafeSystemOneProvider
from pda_notifications.channels.safe_destination import SafeDestinationValidator


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _mapped_validator(mapping: dict[str, set[str]]) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set(mapping.get(host, {"93.184.216.34"}))

    return SafeDestinationValidator(resolve_ips=resolve)


def make_request(**overrides: Any) -> CanonicalDecisionRequest:
    defaults: dict[str, Any] = {
        "target": DecisionTarget(
            provider_id="rest-v1",
            model_id="mcp-content-filter",
            model_version="1.0.0",
            policy_name="default_decision_graph",
            experiment_bucket="treatment_a",
        ),
        "subject": DecisionSubject(entity_type="mcp_item", entity_id="882910"),
        "features": {
            "segmentCode": "TIER_GOLD",
            "accountAgeDays": 420,
            "riskScore": 0.14,
            "isVerified": True,
            "flags": ["PROMO_ELIGIBLE"],
        },
        "request_id": "req-1",
        "trace_id": "trace-1",
        "idempotency_key": "idem-1",
        "caller_service": "mcp-intake",
    }
    defaults.update(overrides)
    return CanonicalDecisionRequest(**defaults)


def _rest_ok_response() -> dict[str, Any]:
    return {
        "decision_id": "dec-20261224-0001",
        "model_version": "1.0.0",
        "outcome": "BLOCK",
        "score": 0.86,
        "reasons": [
            {"code": "PROMPT_INJECTION", "description": "Injection attempt detected"}
        ],
        "latency_ms": 12,
    }


def _client(
    provider: RestDecisionProvider | TypesafeSystemOneProvider,
) -> DecisionClient:
    client = DecisionClient()
    client.register(provider)
    return client


def test_rest_evaluate_maps_canonical_request_and_headers() -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        response = await client.evaluate(make_request())

        assert response.outcome is DecisionOutcome.BLOCK
        assert response.score == 0.86
        assert response.reasons[0].code == "PROMPT_INJECTION"
        assert response.decision_id == "dec-20261224-0001"
        assert captured["url"] == "https://decisions.example.test/v1/decisions:evaluate"
        assert captured["headers"]["x-request-id"] == "req-1"
        assert captured["headers"]["x-trace-id"] == "trace-1"
        assert captured["headers"]["idempotency-key"] == "idem-1"
        body = captured["body"]
        assert body["model_id"] == "mcp-content-filter"
        assert body["model_version"] == "1.0.0"
        assert body["subject"] == {"entity_type": "mcp_item", "entity_id": "882910"}
        assert body["context"]["segment_code"] == "TIER_GOLD"
        assert body["context"]["experiment_bucket"] == "treatment_a"
        assert body["options"]["explain"] is False
        assert body["options"]["shadow_mode"] is False

    asyncio.run(run())


def test_rest_record_mode_posts_to_collection() -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured["url"] = str(request.url)
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            evaluate_mode=EvaluateMode.RECORD,
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        await client.evaluate(make_request())
        assert captured["url"] == "https://decisions.example.test/v1/decisions"

    asyncio.run(run())


def _systemone_config(**overrides: Any) -> TypesafeSystemOneProviderConfig:
    defaults: dict[str, Any] = {
        "provider_id": "systemone-v1",
        "base_url": "https://systemone.example.test",
    }
    defaults.update(overrides)
    return TypesafeSystemOneProviderConfig(**defaults)


def _systemone_request(**overrides: Any) -> CanonicalDecisionRequest:
    defaults: dict[str, Any] = {
        "target": DecisionTarget(
            provider_id="systemone-v1",
            model_id="mcp-content-filter",
            policy_name="default_decision_graph",
            experiment_bucket="treatment_a",
        ),
    }
    defaults.update(overrides)
    return make_request(**defaults)


def test_systemone_maps_canonical_request_to_fixed_payload() -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx2.Response(
            200,
            json={
                "decision_id": "sys-1",
                "outcome": "ALLOW",
                "score": 0.1,
                "reasons": [{"code": "SAFE", "description": "No injection"}],
            },
        )

    provider = TypesafeSystemOneProvider(
        _systemone_config(),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        response = await client.evaluate(_systemone_request())
        assert response.outcome is DecisionOutcome.ALLOW
        assert captured["url"] == "https://systemone.example.test/typesafe/v1/systemone"
        assert captured["headers"]["x-request-id"] == "req-1"
        assert captured["headers"]["x-trace-id"] == "trace-1"
        body = captured["body"]
        assert body["metadata"]["request_id"] == "req-1"
        assert body["metadata"]["caller_service"] == "mcp-intake"
        assert body["metadata"]["timestamp"].endswith("Z")
        assert body["routing"] == {
            "policy_name": "default_decision_graph",
            "experiment_bucket": "treatment_a",
        }
        payload = body["payload"]
        assert payload["user_id"] == 882910
        assert payload["segment_code"] == "TIER_GOLD"
        assert payload["metrics"]["accountAgeDays"] == 420
        assert payload["metrics"]["riskScore"] == 0.14
        assert "VERIFIED" in payload["flags"]
        assert "PROMO_ELIGIBLE" in payload["flags"]

    asyncio.run(run())


def test_systemone_rejects_non_integer_entity_id_without_network_call() -> None:
    calls = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(200, json={})

    provider = TypesafeSystemOneProvider(
        _systemone_config(),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        with pytest.raises(DecisionInvalidInput) as exc_info:
            await client.evaluate(
                _systemone_request(
                    subject=DecisionSubject(entity_type="mcp_item", entity_id="abc")
                )
            )
        assert exc_info.value.code is DecisionErrorCode.INVALID_INPUT
        assert calls == 0

    asyncio.run(run())


def test_systemone_rejects_unknown_segment_code_without_network_call() -> None:
    calls = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(200, json={})

    provider = TypesafeSystemOneProvider(
        _systemone_config(),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        with pytest.raises(DecisionInvalidInput) as exc_info:
            await client.evaluate(
                _systemone_request(
                    features={"segmentCode": "NOT_A_SEGMENT", "isVerified": True}
                )
            )
        assert exc_info.value.code is DecisionErrorCode.INVALID_INPUT
        assert calls == 0

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, DecisionErrorCode.INVALID_INPUT),
        (422, DecisionErrorCode.INVALID_INPUT),
        (401, DecisionErrorCode.UNAUTHORIZED),
        (403, DecisionErrorCode.UNAUTHORIZED),
        (404, DecisionErrorCode.MODEL_NOT_FOUND),
        (408, DecisionErrorCode.TIMEOUT),
        (504, DecisionErrorCode.TIMEOUT),
        (429, DecisionErrorCode.RATE_LIMITED),
        (502, DecisionErrorCode.PROVIDER_UNAVAILABLE),
        (503, DecisionErrorCode.PROVIDER_UNAVAILABLE),
        (500, DecisionErrorCode.INTERNAL_ERROR),
    ],
)
def test_rest_error_normalization_matches_contract(
    status: int, expected: DecisionErrorCode
) -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": {"code": "x"}})

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(max_retries=0),
            fallback=FallbackConfig(strategy=FallbackStrategy.FAIL_FAST),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        with pytest.raises(Exception) as exc_info:
            await client.evaluate(make_request())
        from pda_decision_providers.errors import DecisionError

        assert isinstance(exc_info.value, DecisionError)
        assert exc_info.value.code is expected

    asyncio.run(run())


@pytest.mark.parametrize(
    ("grpc_status", "expected"),
    [
        ("INVALID_ARGUMENT", DecisionErrorCode.INVALID_INPUT),
        ("UNAUTHENTICATED", DecisionErrorCode.UNAUTHORIZED),
        ("PERMISSION_DENIED", DecisionErrorCode.UNAUTHORIZED),
        ("NOT_FOUND", DecisionErrorCode.MODEL_NOT_FOUND),
        ("DEADLINE_EXCEEDED", DecisionErrorCode.TIMEOUT),
        ("RESOURCE_EXHAUSTED", DecisionErrorCode.RATE_LIMITED),
        ("UNAVAILABLE", DecisionErrorCode.PROVIDER_UNAVAILABLE),
        ("INTERNAL", DecisionErrorCode.INTERNAL_ERROR),
        ("UNKNOWN", DecisionErrorCode.INTERNAL_ERROR),
        (3, DecisionErrorCode.INVALID_INPUT),
        (14, DecisionErrorCode.PROVIDER_UNAVAILABLE),
    ],
)
def test_grpc_status_normalization_matches_contract(
    grpc_status, expected: DecisionErrorCode
) -> None:
    from pda_decision_providers.grpc_errors import classify_grpc_status

    assert classify_grpc_status(grpc_status) is expected


def test_retry_retries_transient_errors_then_succeeds() -> None:
    calls = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx2.Response(503, json={"error": {"code": "unavailable"}})
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(
                max_retries=2, base_delay_seconds=0.001, max_delay_seconds=0.002
            ),
            fallback=FallbackConfig(strategy=FallbackStrategy.FAIL_FAST),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        response = await client.evaluate(make_request())
        assert response.outcome is DecisionOutcome.BLOCK
        assert calls == 3

    asyncio.run(run())


def test_retry_stops_after_max_retries_and_returns_fallback() -> None:
    calls = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(503, json={"error": {"code": "unavailable"}})

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(
                max_retries=2, base_delay_seconds=0.001, max_delay_seconds=0.002
            ),
            fallback=FallbackConfig(
                strategy=FallbackStrategy.DEFAULT_OUTCOME, default_outcome="QUARANTINE"
            ),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        response = await client.evaluate(make_request())
        assert calls == 3  # initial + 2 retries
        assert response.outcome is DecisionOutcome.QUARANTINE
        assert response.raw_metadata["fallback"] is True

    asyncio.run(run())


def test_client_error_is_not_retried() -> None:
    calls = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(400, json={"error": {"code": "bad"}})

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(
                max_retries=2, base_delay_seconds=0.001, max_delay_seconds=0.002
            ),
            fallback=FallbackConfig(strategy=FallbackStrategy.FAIL_FAST),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        with pytest.raises(DecisionInvalidInput):
            await client.evaluate(make_request())
        assert calls == 1

    asyncio.run(run())


def test_timeout_is_enforced_within_budget() -> None:
    started = asyncio.Event()

    async def handler(request: httpx2.Request) -> httpx2.Response:
        started.set()
        await asyncio.Event().wait()
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            timeout_ms=100,
            max_timeout_ms=100,
            retry=RetryConfig(max_retries=0),
            fallback=FallbackConfig(strategy=FallbackStrategy.FAIL_FAST),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        from pda_decision_providers.errors import DecisionTimeout

        with pytest.raises(DecisionTimeout):
            await client.evaluate(make_request())
        assert started.is_set()

    asyncio.run(run())


def test_circuit_opens_after_threshold_and_returns_fallback() -> None:
    calls = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(503, json={"error": {"code": "unavailable"}})

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(max_retries=0),
            circuit=CircuitBreakerConfig(
                failure_rate_threshold=0.5,
                minimum_calls=4,
                window_seconds=60.0,
                recovery_timeout_seconds=9999.0,
            ),
            fallback=FallbackConfig(
                strategy=FallbackStrategy.DEFAULT_OUTCOME, default_outcome="QUARANTINE"
            ),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        for _ in range(4):
            response = await client.evaluate(make_request())
            assert response.outcome is DecisionOutcome.QUARANTINE
        assert calls == 4
        # Circuit is now open; further calls are rejected without hitting the transport.
        response = await client.evaluate(make_request())
        assert response.outcome is DecisionOutcome.QUARANTINE
        assert calls == 4

    asyncio.run(run())


def test_queue_default_concurrency_is_one_sequential() -> None:
    from pda_decision_providers.config import QueueConfig

    assert QueueConfig().concurrency == 1
    assert QueueConfig().buffer_size == 20

    active = 0
    peak = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        await asyncio.gather(*[client.evaluate(make_request()) for _ in range(5)])
        assert peak == 1

    asyncio.run(run())


def test_queue_concurrency_n_caps_parallel_calls() -> None:
    from pda_decision_providers.config import QueueConfig

    active = 0
    peak = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            queue=QueueConfig(concurrency=3, buffer_size=20),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        await asyncio.gather(*[client.evaluate(make_request()) for _ in range(9)])
        assert peak == 3

    asyncio.run(run())


def test_queue_rejects_when_buffer_full_with_clear_error() -> None:
    from pda_decision_providers.config import QueueConfig

    gate = asyncio.Event()
    started = asyncio.Event()
    primary_calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        primary_calls.append(request.method)
        if request.method == "GET":
            return httpx2.Response(200, json=_rest_ok_response())
        started.set()
        await gate.wait()
        return httpx2.Response(200, json=_rest_ok_response())

    async def secondary_handler(request: httpx2.Request) -> httpx2.Response:
        pytest.fail("A full queue must not fail over to a secondary provider")

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            queue=QueueConfig(concurrency=1, buffer_size=2),
            fallback=FallbackConfig(
                strategy=FallbackStrategy.SECONDARY_PROVIDER,
                secondary_provider_id="secondary",
            ),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)
    client.register(
        RestDecisionProvider(
            RestDecisionProviderConfig(
                provider_id="secondary", base_url="https://secondary.example.test"
            ),
            metrics=DecisionMetrics(),
            validator=_public_validator(),
            transport=httpx2.MockTransport(secondary_handler),
        )
    )

    async def run() -> None:
        # 1 running + 2 buffered = 3 accepted.
        tasks = [asyncio.create_task(client.evaluate(make_request())) for _ in range(4)]
        await started.wait()
        await asyncio.sleep(0.01)
        with pytest.raises(DecisionQueueFull) as exc_info:
            await tasks[3]
        assert exc_info.value.code is DecisionErrorCode.QUEUE_FULL
        assert exc_info.value.code == "REQUEST_QUEUE_FULL"
        with pytest.raises(DecisionQueueFull):
            await provider.batch_evaluate([make_request()])
        with pytest.raises(DecisionQueueFull):
            await client.get_decision("audit-id")
        with pytest.raises(DecisionQueueFull):
            await client.health_check("rest-v1")
        gate.set()
        await asyncio.gather(tasks[0], tasks[1], tasks[2])
        assert primary_calls == ["POST", "POST", "POST"]

    asyncio.run(run())


def test_queue_config_can_change_without_restart() -> None:
    from pda_decision_providers.config import QueueConfig

    active = 0
    peak = 0

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            queue=QueueConfig(concurrency=1, buffer_size=20),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        provider.update_queue_config(QueueConfig(concurrency=4, buffer_size=20))
        await asyncio.gather(*[client.evaluate(make_request()) for _ in range(8)])
        assert peak == 4

    asyncio.run(run())


def test_shadow_mode_does_not_affect_primary_latency_on_secondary_failure() -> None:
    from pda_decision_providers.config import ShadowConfig
    from pda_decision_providers.model import DecisionOptions

    primary_calls = 0
    shadow_calls = 0
    shadow_started = asyncio.Event()
    shadow_release = asyncio.Event()
    shadow_finished = asyncio.Event()

    async def primary_handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal primary_calls
        primary_calls += 1
        return httpx2.Response(200, json=_rest_ok_response())

    async def shadow_handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal shadow_calls
        shadow_calls += 1
        shadow_started.set()
        try:
            await shadow_release.wait()
            return httpx2.Response(200, json=_rest_ok_response())
        finally:
            shadow_finished.set()

    primary = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            shadow=ShadowConfig(shadow_provider_id="rest-shadow"),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(primary_handler),
    )
    shadow = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-shadow",
            base_url="https://shadow.example.test",
            timeout_ms=60_000,
            max_timeout_ms=60_000,
            retry=RetryConfig(max_retries=0),
            fallback=FallbackConfig(strategy=FallbackStrategy.FAIL_FAST),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(shadow_handler),
    )
    client = DecisionClient()
    client.register(primary)
    client.register(shadow)

    async def run() -> None:
        response = await client.evaluate(
            make_request(options=DecisionOptions(shadow_mode=True))
        )
        assert response.outcome is DecisionOutcome.BLOCK
        assert primary_calls == 1
        # The primary result must return while the shadow call is still pending.
        await asyncio.wait_for(shadow_started.wait(), timeout=1)
        assert not shadow_finished.is_set()
        assert shadow_calls == 1
        shadow_release.set()
        await asyncio.wait_for(shadow_finished.wait(), timeout=1)

    asyncio.run(asyncio.wait_for(run(), timeout=5))


def test_metrics_expose_requests_latency_circuit_and_queue() -> None:
    metrics = DecisionMetrics()

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
        ),
        metrics=metrics,
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        await client.evaluate(make_request())
        rendered = metrics.render()
        assert "decision_adapter_requests_total" in rendered
        assert "decision_adapter_latency_ms" in rendered
        assert "decision_adapter_circuit_state" in rendered
        assert "decision_adapter_fallback_total" in rendered
        assert "decision_adapter_queue_depth" in rendered
        assert "decision_adapter_queue_rejected_total" in rendered
        assert "decision_adapter_inflight_slots" in rendered
        assert 'provider_id="rest-v1"' in rendered

    asyncio.run(run())


def test_logs_redact_authorization_and_pii_features(caplog) -> None:
    import logging

    secret = "sk-decision-secret-never-expose"

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            auth=AuthConfig(auth_type=AuthType.BEARER_TOKEN),
            pii_features=("email",),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        with caplog.at_level(logging.INFO):
            await client.evaluate(
                make_request(
                    features={"email": "person@example.test", "riskScore": 0.1}
                )
            )
        assert secret not in caplog.text
        assert "person@example.test" not in caplog.text
        assert "trace-1" in caplog.text or "req-1" in caplog.text

    asyncio.run(run())


def test_secondary_provider_failover_on_primary_failure() -> None:
    secondary_calls = 0

    async def primary_handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(503, json={"error": {"code": "unavailable"}})

    async def secondary_handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal secondary_calls
        secondary_calls += 1
        return httpx2.Response(200, json=_rest_ok_response())

    primary = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-primary",
            base_url="https://primary.example.test",
            retry=RetryConfig(max_retries=0),
            fallback=FallbackConfig(
                strategy=FallbackStrategy.SECONDARY_PROVIDER,
                secondary_provider_id="rest-secondary",
            ),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(primary_handler),
    )
    secondary = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-secondary",
            base_url="https://secondary.example.test",
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(secondary_handler),
    )
    client = DecisionClient()
    client.register(primary)
    client.register(secondary)

    async def run() -> None:
        response = await client.evaluate(
            make_request(
                target=DecisionTarget(provider_id="rest-primary", model_id="m")
            )
        )
        assert response.outcome is DecisionOutcome.BLOCK
        assert secondary_calls == 1

    asyncio.run(run())


def test_bearer_token_is_injected_into_authorization_header() -> None:
    seen: dict[str, str] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        seen.update(dict(request.headers))
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            auth=AuthConfig(
                auth_type=AuthType.BEARER_TOKEN, token_supplier=lambda: "tok-abc"
            ),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        await client.evaluate(make_request())
        assert seen["authorization"] == "Bearer tok-abc"

    asyncio.run(run())


def test_service_token_is_injected_into_service_header() -> None:
    seen: dict[str, str] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        seen.update(dict(request.headers))
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            auth=AuthConfig(
                auth_type=AuthType.SERVICE_TOKEN, token_supplier=lambda: "svc-xyz"
            ),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        await client.evaluate(make_request())
        assert seen["x-service-token"] == "svc-xyz"

    asyncio.run(run())


def test_batch_evaluate_returns_one_response_per_request() -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        responses = await client.batch_evaluate([make_request(), make_request()])
        assert len(responses) == 2
        assert all(r.outcome is DecisionOutcome.BLOCK for r in responses)

    asyncio.run(run())


def test_rest_get_decision_fetches_audit_by_id() -> None:
    seen: dict[str, str] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        return httpx2.Response(
            200,
            json={
                "decision_id": "dec-1",
                "outcome": "BLOCK",
                "metadata": {"rule": "injection"},
            },
        )

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )

    async def run() -> None:
        audit = await provider.get_decision("dec-1")
        assert seen["url"] == "https://decisions.example.test/v1/decisions/dec-1"
        assert audit.decision_id == "dec-1"
        assert audit.outcome is DecisionOutcome.BLOCK

    asyncio.run(run())


def test_rest_batch_evaluate_sends_single_batch_request() -> None:
    calls = 0
    captured: dict[str, Any] = {}
    evaluating = asyncio.Event()
    release_evaluation = asyncio.Event()

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        if not request.url.path.endswith(":batchEvaluate"):
            evaluating.set()
            await release_evaluation.wait()
            return httpx2.Response(200, json=_rest_ok_response())
        calls += 1
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx2.Response(
            200,
            json={
                "responses": [
                    _rest_ok_response(),
                    _rest_ok_response(),
                ]
            },
        )

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )

    async def run() -> None:
        active = asyncio.create_task(provider.evaluate(make_request()))
        await asyncio.wait_for(evaluating.wait(), timeout=1)
        items = [make_request(), make_request()]
        pending = asyncio.create_task(provider.batch_evaluate(items))
        await asyncio.sleep(0)
        assert calls == 0
        items.clear()
        release_evaluation.set()
        _, responses = await asyncio.wait_for(
            asyncio.gather(active, pending), timeout=1
        )
        assert calls == 1
        assert captured["url"].endswith("/v1/decisions:batchEvaluate")
        assert len(captured["body"]["requests"]) == 2
        assert len(responses) == 2

    asyncio.run(run())


def test_request_id_header_and_body_share_one_generated_uuid() -> None:
    from pda_decision_providers.model import DecisionOptions  # noqa: F401

    captured: dict[str, Any] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx2.Response(200, json=_rest_ok_response())

    provider = TypesafeSystemOneProvider(
        _systemone_config(),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        request = _systemone_request(request_id=None, idempotency_key=None)
        await client.evaluate(request)
        assert (
            captured["headers"]["x-request-id"]
            == captured["body"]["metadata"]["request_id"]
        )

    asyncio.run(run())


def test_systemone_grpc_transport_is_explicitly_unsupported() -> None:
    from pda_decision_providers.config import SystemOneTransport
    from pda_decision_providers.errors import UnsupportedError

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={})

    provider = TypesafeSystemOneProvider(
        _systemone_config(transport=SystemOneTransport.GRPC),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        with pytest.raises(UnsupportedError):
            await client.evaluate(_systemone_request())

    asyncio.run(run())


def test_circuit_open_honors_fail_fast_strategy() -> None:
    from pda_decision_providers.errors import DecisionProviderUnavailable

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(503, json={"error": {"code": "unavailable"}})

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(max_retries=0),
            circuit=CircuitBreakerConfig(
                failure_rate_threshold=0.5,
                minimum_calls=2,
                window_seconds=60.0,
                recovery_timeout_seconds=9999.0,
            ),
            fallback=FallbackConfig(strategy=FallbackStrategy.FAIL_FAST),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        for _ in range(2):
            with pytest.raises(DecisionProviderUnavailable):
                await client.evaluate(make_request())
        with pytest.raises(DecisionProviderUnavailable):
            await client.evaluate(make_request())

    asyncio.run(run())


def test_config_reload_updates_existing_provider_in_place(tmp_path: Path) -> None:
    config_file = tmp_path / "decision.json"
    settings: dict[str, Any] = {
        provider_id: {
            "type": "rest_decisions_v1",
            "provider_id": provider_id,
            "base_url": "https://decisions.example.test",
            "timeout_ms": 2000,
        }
        for provider_id in ("decisions-primary", "decisions-secondary")
    }
    settings["decisions-secondary"]["queue"] = {"concurrency": 2, "buffer_size": 0}
    config_file.write_text(
        json.dumps({"decision_providers": settings}), encoding="utf-8"
    )
    client = DecisionClient()
    assert client.metrics is process_decision_metrics
    release = asyncio.Event()
    starts = {name: asyncio.Event() for name in ("one", "two", "three", "four")}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        starts[request.headers["X-Request-Id"]].set()
        await release.wait()
        return httpx2.Response(200, json=_rest_ok_response())

    for provider_id in settings:
        client.register(
            RestDecisionProvider(
                RestDecisionProviderConfig(
                    provider_id=provider_id, base_url="https://decisions.example.test"
                ),
                metrics=client.metrics,
                validator=_public_validator(),
                transport=httpx2.MockTransport(handler),
            )
        )
    client.reload_config(config_file)

    def request(provider: str, name: str) -> CanonicalDecisionRequest:
        return make_request(
            target=DecisionTarget(provider_id=provider, model_id="reload"),
            request_id=name,
        )

    async def run() -> None:
        primary = "decisions-primary"
        secondary = "decisions-secondary"
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(client.evaluate(request(primary, "one")))
            await starts["one"].wait()
            tasks.create_task(client.evaluate(request(primary, "two")))
            await asyncio.sleep(0)
            assert not starts["two"].is_set()
            assert (
                f'decision_adapter_queue_depth{{provider_id="{primary}"}} 1'
                in process_decision_metrics.render()
            )

            tasks.create_task(client.evaluate(request(secondary, "three")))
            tasks.create_task(client.evaluate(request(secondary, "four")))
            await starts["three"].wait()
            await starts["four"].wait()
            with pytest.raises(DecisionQueueFull):
                await client.evaluate(request(secondary, "rejected-second"))

            settings[primary]["queue"] = {"concurrency": 2, "buffer_size": 0}
            config_file.write_text(
                json.dumps({"decision_providers": settings}), encoding="utf-8"
            )
            client.reload_config(config_file)
            await starts["two"].wait()
            with pytest.raises(DecisionQueueFull):
                await client.evaluate(request(primary, "rejected-first"))

            metrics = process_decision_metrics.render()
            for provider in (primary, secondary):
                assert (
                    f'decision_adapter_queue_depth{{provider_id="{provider}"}} 0'
                    in metrics
                )
                assert (
                    f'decision_adapter_inflight_slots{{provider_id="{provider}"}} 2'
                    in metrics
                )
                assert (
                    f'decision_adapter_queue_rejected_total{{provider_id="{provider}"}} 1.0'
                    in metrics
                )
            release.set()

    asyncio.run(asyncio.wait_for(run(), timeout=5))


@pytest.mark.parametrize(
    ("queue", "field"),
    [
        (None, "object"),
        ([], "object"),
        ({"concurrency": 0}, "concurrency"),
        ({"concurrency": "2"}, "concurrency"),
        ({"buffer_size": -1}, "buffer_size"),
        ({"buffer_size": False}, "buffer_size"),
    ],
)
def test_config_reload_reports_invalid_queue_with_provider_id(
    tmp_path: Path, queue: object, field: str
) -> None:
    config_file = tmp_path / "decision.json"
    config_file.write_text(
        json.dumps(
            {
                "decision_providers": {
                    "example": {
                        "type": "rest_decisions_v1",
                        "provider_id": "example-source",
                        "base_url": "https://decisions.example.test",
                        "queue": queue,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=rf"example-source.*queue.*{field}"):
        DecisionClient().reload_config(config_file)


def test_token_refreshes_once_on_unauthorized_then_retries() -> None:
    from pda_decision_providers.auth import RefreshingTokenSupplier

    calls = 0
    seen_auth: list[str] = []

    def supplier() -> str:
        return "token-v1"

    refreshing = RefreshingTokenSupplier(supplier)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        seen_auth.append(request.headers.get("authorization", ""))
        if calls == 1:
            return httpx2.Response(401, json={"error": {"code": "unauthorized"}})
        return httpx2.Response(200, json=_rest_ok_response())

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            auth=AuthConfig(auth_type=AuthType.BEARER_TOKEN, token_supplier=refreshing),
            retry=RetryConfig(max_retries=0),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    client = _client(provider)

    async def run() -> None:
        response = await client.evaluate(make_request())
        assert response.outcome is DecisionOutcome.BLOCK
        assert calls == 2
        assert seen_auth[0] == "Bearer token-v1"

    asyncio.run(run())


def test_retry_after_header_is_respected_for_rate_limit() -> None:
    calls = 0
    delays: list[float] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx2.Response(
                429,
                headers={"Retry-After": "0.01"},
                json={"error": {"code": "rate_limited"}},
            )
        return httpx2.Response(200, json=_rest_ok_response())

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(
                max_retries=1, base_delay_seconds=5.0, max_delay_seconds=10.0
            ),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )
    provider._sleep = fake_sleep
    client = _client(provider)

    async def run() -> None:
        response = await client.evaluate(make_request())
        assert response.outcome is DecisionOutcome.BLOCK
        assert calls == 2
        assert delays == [0.01]

    asyncio.run(run())


def test_circuit_half_open_then_closes_after_success() -> None:
    from pda_decision_providers.circuit import CircuitBreaker
    from pda_decision_providers.config import CircuitBreakerConfig

    now = [0.0]
    breaker = CircuitBreaker(
        CircuitBreakerConfig(
            failure_rate_threshold=0.5,
            minimum_calls=2,
            window_seconds=60.0,
            recovery_timeout_seconds=10.0,
            half_open_max_calls=1,
        ),
        clock=lambda: now[0],
    )

    # Trip the circuit with consecutive failures.
    breaker.allow()
    breaker.record_failure()
    breaker.allow()
    breaker.record_failure()
    assert breaker.state.value == "open"

    # Before the recovery timeout the circuit stays open.
    from pda_decision_providers.circuit import CircuitOpenError

    now[0] = 5.0
    with pytest.raises(CircuitOpenError):
        breaker.allow()

    # After the recovery timeout it moves to half-open and admits one probe.
    now[0] = 11.0
    breaker.allow()
    assert breaker.state.value == "half_open"

    # A successful probe closes the circuit again.
    breaker.record_success()
    assert breaker.state.value == "closed"

    # Closed circuit admits normal traffic again.
    breaker.allow()


def _health_provider(
    adapter: str,
    handler,
    **overrides: Any,
) -> RestDecisionProvider | TypesafeSystemOneProvider:
    transport = httpx2.MockTransport(handler)
    if adapter == "rest":
        return RestDecisionProvider(
            RestDecisionProviderConfig(
                provider_id="rest-v1",
                base_url="https://decisions.example.test",
                retry=RetryConfig(max_retries=0),
                **overrides,
            ),
            metrics=DecisionMetrics(),
            validator=_public_validator(),
            transport=transport,
        )
    return TypesafeSystemOneProvider(
        _systemone_config(retry=RetryConfig(max_retries=0), **overrides),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=transport,
    )


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_health_check_probes_base_url_with_auth(adapter: str) -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        return httpx2.Response(200, json={"status": "ok"})

    provider = _health_provider(
        adapter,
        handler,
        auth=AuthConfig(
            auth_type=AuthType.BEARER_TOKEN,
            token_supplier=lambda: "decision-secret",
        ),
    )

    async def run() -> None:
        status = await provider.health_check()
        assert status.healthy is True
        assert status.provider_id == (
            "rest-v1" if adapter == "rest" else "systemone-v1"
        )
        assert captured["method"] == "GET"
        assert captured["url"] == (
            "https://decisions.example.test"
            if adapter == "rest"
            else "https://systemone.example.test"
        )
        assert captured["headers"]["authorization"] == "Bearer decision-secret"

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, "unauthorized"),
        (403, "unauthorized"),
        (500, "unavailable"),
        (503, "unavailable"),
    ],
)
def test_decision_health_check_normalizes_http_errors(
    adapter: str, status_code: int, expected: str
) -> None:
    from pda_decision_providers.errors import (
        DecisionProviderUnavailable,
        DecisionUnauthorized,
    )

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status_code, json={"error": {"code": "x"}})

    provider = _health_provider(adapter, handler)
    expected_error = (
        DecisionUnauthorized
        if expected == "unauthorized"
        else DecisionProviderUnavailable
    )

    async def run() -> None:
        with pytest.raises(expected_error):
            await provider.health_check()

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_health_check_caps_probe_timeout_at_ten_seconds(
    adapter: str,
) -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured["timeout"] = request.extensions.get("timeout")
        return httpx2.Response(200, json={"status": "ok"})

    provider = _health_provider(
        adapter,
        handler,
        timeout_ms=60_000,
        max_timeout_ms=60_000,
    )

    async def run() -> None:
        status = await provider.health_check()
        assert status.healthy is True
        assert captured["timeout"] is not None
        assert captured["timeout"]["read"] == 10.0
        assert captured["timeout"]["connect"] == 10.0

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_health_check_has_minimum_timeout_budget(adapter: str) -> None:
    captured: dict[str, Any] = {}

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured["timeout"] = request.extensions.get("timeout")
        return httpx2.Response(200, json={"status": "ok"})

    provider = _health_provider(
        adapter,
        handler,
        timeout_ms=150,
        max_timeout_ms=150,
    )

    async def run() -> None:
        status = await provider.health_check()
        assert status.healthy is True
        assert captured["timeout"] is not None
        assert captured["timeout"]["read"] == 2.0
        assert captured["timeout"]["connect"] == 2.0

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
@pytest.mark.parametrize("status_code", [301, 302, 307])
def test_decision_health_check_treats_redirect_as_healthy_without_following(
    adapter: str, status_code: int
) -> None:
    calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return httpx2.Response(
            status_code,
            headers={"Location": "https://169.254.169.254/latest/meta-data"},
            json={"status": "redirect"},
        )

    provider = _health_provider(adapter, handler)

    async def run() -> None:
        status = await provider.health_check()
        assert status.healthy is True
        assert calls == [_health_base_url(adapter)]

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_health_check_configured_health_path_redirect_is_healthy(
    adapter: str,
) -> None:
    calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return httpx2.Response(
            302,
            headers={"Location": "https://10.0.0.1/healthz"},
            json={"status": "redirect"},
        )

    provider = _health_provider(adapter, handler, health_path="/healthz")

    async def run() -> None:
        status = await provider.health_check()
        assert status.healthy is True
        assert calls == [f"{_health_base_url(adapter)}/healthz"]

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_health_check_normalizes_timeout_and_transport_errors(
    adapter: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pda_decision_providers.base as base_module
    from pda_decision_providers.errors import (
        DecisionProviderUnavailable,
        DecisionTimeout,
    )

    monkeypatch.setattr(base_module, "_MIN_HEALTH_TIMEOUT_SECONDS", 0.05)

    async def slow(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(5)
        return httpx2.Response(200, json={"status": "ok"})

    slow_provider = _health_provider(
        adapter,
        slow,
        timeout_ms=50,
        max_timeout_ms=50,
    )

    async def broken(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down")

    broken_provider = _health_provider(adapter, broken)

    async def run() -> None:
        with pytest.raises(DecisionTimeout):
            await slow_provider.health_check()
        with pytest.raises(DecisionProviderUnavailable):
            await broken_provider.health_check()

    asyncio.run(run())


def _health_base_url(adapter: str) -> str:
    return (
        "https://decisions.example.test"
        if adapter == "rest"
        else "https://systemone.example.test"
    )


def _decision_endpoint_url(adapter: str) -> str:
    base = _health_base_url(adapter)
    if adapter == "rest":
        return f"{base}/v1/decisions"
    return f"{base}/typesafe/v1/systemone"


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_health_check_uses_configured_health_path_without_root(
    adapter: str,
) -> None:
    calls: list[tuple[str, str | None]] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append((str(request.url), request.headers.get("authorization")))
        if request.url.path == "/healthz":
            return httpx2.Response(200, json={"status": "ok"})
        return httpx2.Response(404, json={"error": {"code": "not_found"}})

    provider = _health_provider(
        adapter,
        handler,
        health_path="/healthz",
        auth=AuthConfig(
            auth_type=AuthType.BEARER_TOKEN,
            token_supplier=lambda: "decision-secret",
        ),
    )

    async def run() -> None:
        status = await provider.health_check()
        assert status.healthy is True
        assert calls == [
            (f"{_health_base_url(adapter)}/healthz", "Bearer decision-secret")
        ]

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_health_check_configured_health_path_404_does_not_fallback(
    adapter: str,
) -> None:
    calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return httpx2.Response(404, json={"error": {"code": "not_found"}})

    provider = _health_provider(adapter, handler, health_path="/healthz")

    async def run() -> None:
        status = await provider.health_check()
        assert status.healthy is False
        assert calls == [f"{_health_base_url(adapter)}/healthz"]

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
@pytest.mark.parametrize("root_status", [404, 405])
@pytest.mark.parametrize(
    ("fallback_status", "expected_healthy"),
    [(200, True), (405, True), (404, False)],
)
def test_decision_health_check_falls_back_to_decision_endpoint_on_root_404_or_405(
    adapter: str,
    root_status: int,
    fallback_status: int,
    expected_healthy: bool,
) -> None:
    calls: list[tuple[str, str | None]] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append((str(request.url), request.headers.get("authorization")))
        if len(calls) == 1:
            return httpx2.Response(root_status, json={"error": {"code": "x"}})
        return httpx2.Response(fallback_status, json={"error": {"code": "x"}})

    provider = _health_provider(
        adapter,
        handler,
        auth=AuthConfig(
            auth_type=AuthType.BEARER_TOKEN,
            token_supplier=lambda: "decision-secret",
        ),
    )

    async def run() -> None:
        status = await provider.health_check()
        assert status.healthy is expected_healthy
        assert calls == [
            (_health_base_url(adapter), "Bearer decision-secret"),
            (_decision_endpoint_url(adapter), "Bearer decision-secret"),
        ]

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
@pytest.mark.parametrize(
    ("status_code", "expected_error"),
    [
        (401, DecisionUnauthorized),
        (403, DecisionUnauthorized),
        (500, DecisionProviderUnavailable),
        (503, DecisionProviderUnavailable),
    ],
)
def test_decision_health_check_root_auth_and_server_errors_do_not_fallback(
    adapter: str,
    status_code: int,
    expected_error: type[Exception],
) -> None:
    calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return httpx2.Response(status_code, json={"error": {"code": "x"}})

    provider = _health_provider(adapter, handler)

    async def run() -> None:
        with pytest.raises(expected_error):
            await provider.health_check()
        assert calls == [_health_base_url(adapter)]

    asyncio.run(run())


def _half_open_provider(handler) -> RestDecisionProvider:
    return RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(max_retries=0),
            circuit=CircuitBreakerConfig(
                failure_rate_threshold=0.5,
                minimum_calls=1,
                window_seconds=60.0,
                recovery_timeout_seconds=0.0,
                half_open_max_calls=1,
            ),
            fallback=FallbackConfig(strategy=FallbackStrategy.FAIL_FAST),
        ),
        metrics=DecisionMetrics(),
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )


def test_circuit_half_open_probe_released_on_cancellation() -> None:
    from pda_decision_providers.circuit import CircuitState
    from pda_decision_providers.errors import DecisionProviderUnavailable

    mode = ["503"]

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if mode[0] == "503":
            return httpx2.Response(503, json={"error": {"code": "unavailable"}})
        if mode[0] == "cancel":
            raise asyncio.CancelledError()
        return httpx2.Response(200, json=_rest_ok_response())

    provider = _half_open_provider(handler)

    async def run() -> None:
        with pytest.raises(DecisionProviderUnavailable):
            await provider.evaluate(make_request())
        assert provider._breaker.state is CircuitState.OPEN

        mode[0] = "cancel"
        with pytest.raises(asyncio.CancelledError):
            await provider.evaluate(make_request())
        assert provider._breaker.state is CircuitState.HALF_OPEN

        mode[0] = "200"
        response = await provider.evaluate(make_request())
        assert response.outcome is DecisionOutcome.BLOCK

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
@pytest.mark.parametrize(
    "base_url",
    [
        "https://127.0.0.1",
        "https://10.0.0.1",
        "https://169.254.169.254",
        "https://[::1]",
    ],
)
def test_decision_provider_rejects_literal_private_or_metadata_endpoint(
    adapter: str, base_url: str
) -> None:
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, json=_rest_ok_response())

    retry = RetryConfig(max_retries=0)
    fallback = FallbackConfig(strategy=FallbackStrategy.FAIL_FAST)
    if adapter == "rest":
        provider: RestDecisionProvider | TypesafeSystemOneProvider = (
            RestDecisionProvider(
                RestDecisionProviderConfig(
                    provider_id="rest-v1",
                    base_url=base_url,
                    retry=retry,
                    fallback=fallback,
                ),
                metrics=DecisionMetrics(),
                validator=_public_validator(),
                transport=httpx2.MockTransport(handler),
            )
        )
    else:
        provider = TypesafeSystemOneProvider(
            _systemone_config(base_url=base_url, retry=retry, fallback=fallback),
            metrics=DecisionMetrics(),
            validator=_public_validator(),
            transport=httpx2.MockTransport(handler),
        )

    async def run() -> None:
        request = make_request() if adapter == "rest" else _systemone_request()
        with pytest.raises(DecisionProviderUnavailable):
            await provider.evaluate(request)
        assert calls == []
        with pytest.raises(DecisionProviderUnavailable):
            await provider.health_check()
        assert calls == []
        if adapter == "rest":
            with pytest.raises(DecisionProviderUnavailable):
                await provider.get_decision("dec-1")
            assert calls == []

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_provider_allows_private_network_only_with_opt_in(
    adapter: str,
) -> None:
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if adapter == "rest":
            return httpx2.Response(200, json=_rest_ok_response())
        return httpx2.Response(
            200,
            json={
                "decision_id": "sys-1",
                "outcome": "ALLOW",
                "score": 0.1,
                "reasons": [{"code": "SAFE", "description": "No injection"}],
            },
        )

    retry = RetryConfig(max_retries=0)
    fallback = FallbackConfig(strategy=FallbackStrategy.FAIL_FAST)
    if adapter == "rest":
        provider: RestDecisionProvider | TypesafeSystemOneProvider = (
            RestDecisionProvider(
                RestDecisionProviderConfig(
                    provider_id="rest-v1",
                    base_url="https://10.0.0.1",
                    retry=retry,
                    fallback=fallback,
                ),
                metrics=DecisionMetrics(),
                transport=httpx2.MockTransport(handler),
                validator=_public_validator(),
                allow_private_network=True,
            )
        )
    else:
        provider = TypesafeSystemOneProvider(
            _systemone_config(
                base_url="https://10.0.0.1", retry=retry, fallback=fallback
            ),
            metrics=DecisionMetrics(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            allow_private_network=True,
        )

    async def run() -> None:
        request = make_request() if adapter == "rest" else _systemone_request()
        response = await provider.evaluate(request)
        assert response.outcome in {DecisionOutcome.BLOCK, DecisionOutcome.ALLOW}
        assert len(calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
@pytest.mark.parametrize(
    "resolved_ip", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1"]
)
def test_decision_provider_rejects_private_resolution(
    adapter: str, resolved_ip: str
) -> None:
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, json=_rest_ok_response())

    retry = RetryConfig(max_retries=0)
    fallback = FallbackConfig(strategy=FallbackStrategy.FAIL_FAST)
    if adapter == "rest":
        provider: RestDecisionProvider | TypesafeSystemOneProvider = (
            RestDecisionProvider(
                RestDecisionProviderConfig(
                    provider_id="rest-v1",
                    base_url="https://decisions.example.test",
                    retry=retry,
                    fallback=fallback,
                ),
                metrics=DecisionMetrics(),
                transport=httpx2.MockTransport(handler),
                validator=_mapped_validator({"decisions.example.test": {resolved_ip}}),
            )
        )
    else:
        provider = TypesafeSystemOneProvider(
            _systemone_config(retry=retry, fallback=fallback),
            metrics=DecisionMetrics(),
            transport=httpx2.MockTransport(handler),
            validator=_mapped_validator({"systemone.example.test": {resolved_ip}}),
        )

    async def run() -> None:
        request = make_request() if adapter == "rest" else _systemone_request()
        with pytest.raises(DecisionProviderUnavailable):
            await provider.evaluate(request)
        assert calls == []

    asyncio.run(run())


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_provider_pins_public_destination_and_disables_redirects_and_env(
    monkeypatch: pytest.MonkeyPatch, adapter: str
) -> None:
    import pda_decision_providers.rest as rest_module
    import pda_decision_providers.systemone as systemone_module

    module = rest_module if adapter == "rest" else systemone_module
    pinned_calls: list[tuple[str, str, int]] = []
    client_options: list[dict[str, object]] = []
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if adapter == "rest":
            return httpx2.Response(200, json=_rest_ok_response())
        return httpx2.Response(
            200,
            json={
                "decision_id": "sys-1",
                "outcome": "ALLOW",
                "score": 0.1,
                "reasons": [{"code": "SAFE", "description": "No injection"}],
            },
        )

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(
            self, *, pinned_ip: str, host: str, port: int, **kwargs: object
        ) -> None:
            del kwargs
            pinned_calls.append((pinned_ip, host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: object, **kwargs: object) -> httpx2.AsyncClient:
        client_options.append(dict(kwargs))
        if kwargs.get("transport") is None:
            kwargs["transport"] = httpx2.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(module.httpx2, "AsyncClient", recording_client)

    retry = RetryConfig(max_retries=0)
    fallback = FallbackConfig(strategy=FallbackStrategy.FAIL_FAST)
    base_url = "https://93.184.216.34"
    if adapter == "rest":
        provider: RestDecisionProvider | TypesafeSystemOneProvider = (
            RestDecisionProvider(
                RestDecisionProviderConfig(
                    provider_id="rest-v1",
                    base_url=base_url,
                    retry=retry,
                    fallback=fallback,
                ),
                metrics=DecisionMetrics(),
                validator=_public_validator(),
            )
        )
    else:
        provider = TypesafeSystemOneProvider(
            _systemone_config(base_url=base_url, retry=retry, fallback=fallback),
            metrics=DecisionMetrics(),
            validator=_public_validator(),
        )

    async def run() -> None:
        request = make_request() if adapter == "rest" else _systemone_request()
        response = await provider.evaluate(request)
        assert response.outcome in {DecisionOutcome.BLOCK, DecisionOutcome.ALLOW}

    asyncio.run(run())
    assert pinned_calls == [("93.184.216.34", "93.184.216.34", 443)]
    assert len(calls) == 1
    assert client_options
    assert all(options.get("trust_env") is False for options in client_options)
    assert all(options.get("follow_redirects") is False for options in client_options)


@pytest.mark.parametrize("adapter", ["rest", "systemone"])
def test_decision_provider_forwards_all_validated_addresses_to_pinned_transport(
    monkeypatch: pytest.MonkeyPatch, adapter: str
) -> None:
    import pda_decision_providers.rest as rest_module
    import pda_decision_providers.systemone as systemone_module

    module = rest_module if adapter == "rest" else systemone_module
    captured: list[tuple[str, ...] | None] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        del request
        if adapter == "rest":
            return httpx2.Response(200, json=_rest_ok_response())
        return httpx2.Response(
            200,
            json={
                "decision_id": "sys-1",
                "outcome": "ALLOW",
                "score": 0.1,
                "reasons": [{"code": "SAFE", "description": "No injection"}],
            },
        )

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(
            self,
            *,
            pinned_ip: str,
            host: str,
            port: int,
            addresses: tuple[str, ...] | None = None,
            **kwargs: object,
        ) -> None:
            del pinned_ip, host, port, kwargs
            captured.append(addresses)
            super().__init__(handler)

    async def resolve(_host: str, _port: int) -> set[str]:
        return {"93.184.216.34", "93.184.216.35"}

    validator = SafeDestinationValidator(resolve_ips=resolve)
    monkeypatch.setattr(module, "PinnedTransport", FakePinnedTransport)

    retry = RetryConfig(max_retries=0)
    fallback = FallbackConfig(strategy=FallbackStrategy.FAIL_FAST)
    if adapter == "rest":
        provider: RestDecisionProvider | TypesafeSystemOneProvider = (
            RestDecisionProvider(
                RestDecisionProviderConfig(
                    provider_id="rest-v1",
                    base_url="https://decisions.example.test",
                    retry=retry,
                    fallback=fallback,
                ),
                metrics=DecisionMetrics(),
                validator=validator,
            )
        )
    else:
        provider = TypesafeSystemOneProvider(
            _systemone_config(
                base_url="https://systemone.example.test",
                retry=retry,
                fallback=fallback,
            ),
            metrics=DecisionMetrics(),
            validator=validator,
        )

    async def run() -> None:
        request = make_request() if adapter == "rest" else _systemone_request()
        await provider.evaluate(request)

    asyncio.run(run())
    assert captured == [("93.184.216.34", "93.184.216.35")]


def test_circuit_half_open_probe_released_on_unexpected_exception() -> None:
    from pda_decision_providers.circuit import CircuitState
    from pda_decision_providers.errors import DecisionProviderUnavailable

    mode = ["503"]

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if mode[0] == "503":
            return httpx2.Response(503, json={"error": {"code": "unavailable"}})
        if mode[0] == "boom":
            raise RuntimeError("unexpected transport failure")
        return httpx2.Response(200, json=_rest_ok_response())

    provider = _half_open_provider(handler)

    async def run() -> None:
        with pytest.raises(DecisionProviderUnavailable):
            await provider.evaluate(make_request())
        assert provider._breaker.state is CircuitState.OPEN

        mode[0] = "boom"
        with pytest.raises(RuntimeError):
            await provider.evaluate(make_request())
        assert provider._breaker.state is CircuitState.HALF_OPEN

        mode[0] = "200"
        response = await provider.evaluate(make_request())
        assert response.outcome is DecisionOutcome.BLOCK

    asyncio.run(run())


def test_circuit_half_open_probe_released_on_breaker_exempt_error() -> None:
    from pda_decision_providers.circuit import CircuitState

    mode = ["503"]

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if mode[0] == "503":
            return httpx2.Response(503, json={"error": {"code": "unavailable"}})
        if mode[0] == "401":
            return httpx2.Response(401, json={"error": {"code": "unauthorized"}})
        return httpx2.Response(200, json=_rest_ok_response())

    provider = _half_open_provider(handler)

    async def run() -> None:
        with pytest.raises(DecisionProviderUnavailable):
            await provider.evaluate(make_request())
        assert provider._breaker.state is CircuitState.OPEN

        mode[0] = "401"
        with pytest.raises(DecisionUnauthorized):
            await provider.evaluate(make_request())
        assert provider._breaker.state is CircuitState.HALF_OPEN

        mode[0] = "200"
        response = await provider.evaluate(make_request())
        assert response.outcome is DecisionOutcome.BLOCK

    asyncio.run(run())


@pytest.mark.parametrize(
    "strategy", [FallbackStrategy.FAIL_FAST, FallbackStrategy.DEFAULT_OUTCOME]
)
def test_circuit_half_open_busy_rejection_does_not_reopen_circuit(
    strategy: FallbackStrategy,
) -> None:
    from pda_decision_providers.circuit import CircuitState
    from pda_decision_providers.config import QueueConfig

    started = asyncio.Event()
    release = asyncio.Event()
    mode = ["503"]

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if mode[0] == "503":
            return httpx2.Response(503, json={"error": {"code": "unavailable"}})
        if mode[0] == "probe":
            started.set()
            await release.wait()
        return httpx2.Response(200, json=_rest_ok_response())

    metrics = DecisionMetrics()
    provider = RestDecisionProvider(
        RestDecisionProviderConfig(
            provider_id="rest-v1",
            base_url="https://decisions.example.test",
            retry=RetryConfig(max_retries=0),
            circuit=CircuitBreakerConfig(
                failure_rate_threshold=0.5,
                minimum_calls=1,
                window_seconds=60.0,
                recovery_timeout_seconds=0.0,
                half_open_max_calls=1,
            ),
            fallback=FallbackConfig(strategy=strategy),
            queue=QueueConfig(concurrency=2, buffer_size=4),
        ),
        metrics=metrics,
        validator=_public_validator(),
        transport=httpx2.MockTransport(handler),
    )

    async def run() -> None:
        if strategy is FallbackStrategy.FAIL_FAST:
            with pytest.raises(DecisionProviderUnavailable):
                await provider.evaluate(make_request())
        else:
            fallback = await provider.evaluate(make_request())
            assert fallback.raw_metadata["fallback"] is True
        assert provider._breaker.state is CircuitState.OPEN

        mode[0] = "probe"
        probe = asyncio.create_task(provider.evaluate(make_request()))
        await asyncio.wait_for(started.wait(), timeout=1)
        assert provider._breaker.state is CircuitState.HALF_OPEN

        if strategy is FallbackStrategy.FAIL_FAST:
            with pytest.raises(DecisionProviderUnavailable):
                await provider.evaluate(make_request())
        else:
            rejected = await provider.evaluate(make_request())
            assert rejected.raw_metadata["fallback"] is True
            assert rejected.raw_metadata["reason"] == "circuit_open"
        assert provider._breaker.state is CircuitState.HALF_OPEN
        assert (
            'decision_adapter_circuit_state{provider_id="rest-v1"} 1.0'
            in metrics.render()
        )

        release.set()
        response = await asyncio.wait_for(probe, timeout=1)
        assert response.outcome is DecisionOutcome.BLOCK
        assert provider._breaker.state is CircuitState.CLOSED

        mode[0] = "ok"
        after = await provider.evaluate(make_request())
        assert after.outcome is DecisionOutcome.BLOCK
        assert provider._breaker.state is CircuitState.CLOSED

    asyncio.run(run())
