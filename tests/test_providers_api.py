import asyncio
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from connection_fields import postgres_fields, redis_fields
from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.provider_router import UsageRecord
from pda_api.decision_runtime import DecisionProviderRuntime
from pda_api.main import create_app
from pda_api.provider_service import ProviderAPISettings, ProviderService
from pda_api.providers import install_providers
from pda_api.server import ROOT, create_server_app
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCreateRecord,
    ProviderSpeechOptions,
    ProviderUpdateRecord,
    STTSpeechOptions,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher
from pda_providers.llm import LLMMessage, LLMRequest, LLMTimeout
from pda_providers.mock_llm import MockLLMProvider
from pda_security.safe_destination import SafeDestinationValidator

ORIGIN = "https://companion.example.test"


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def test_adapter_registry_drives_discovery_and_worker(
    tmp_path: Path, monkeypatch
) -> None:
    from pda_providers import adapters
    from pda_providers.llm import LLMTextDelta
    from pda_worker.runtime import build_router_from_provider_store

    contexts = []

    class SyntheticAdapter(adapters.OpenAICompatibleAdapter):
        def create_llm(self, context):
            contexts.append(context)
            return MockLLMProvider(model="synthetic", deltas=("adapter response",))

    monkeypatch.setattr(adapters, "ADAPTERS", {"openai_compatible": SyntheticAdapter()})
    with pytest.raises(ValueError, match="Unsupported provider adapter"):
        adapters.get_adapter("arbitrary.module:factory")

    async def run() -> None:
        owner = uuid4()
        app, store, slots = _make_app(tmp_path, owner_id=owner)
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            result = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "adapter",
                    "endpoint": "https://unused.example.test/v1",
                    "capability_models": {"llm": "synthetic"},
                },
            )
            assert result.status_code == 201
            tested = await client.post(
                f"/api/v1/providers/{result.json()['id']}/test", headers=headers
            )
            assert tested.json()["models"] == ["synthetic"]
            router = await build_router_from_provider_store(
                store, owner, slot_root=slots, initialize_missing_slots=True
            )
            events = [
                event
                async for event in router.stream(
                    LLMRequest(uuid4(), "synthetic", (LLMMessage("user", "fixture"),))
                )
            ]
            assert isinstance(events[0], LLMTextDelta)
            assert events[0].text == "adapter response"
            assert len(contexts) == 2
            assert contexts[0].config.base_url == "https://unused.example.test/v1"

    asyncio.run(run())


def test_live_capability_settings_apply_to_next_request_and_survive_probe(
    tmp_path: Path,
) -> None:
    from pda_providers.llm import UnsupportedLLMModel
    from pda_worker.runtime import build_router_from_provider_store

    bodies: list[dict] = []

    def upstream(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, json={"data": [{"id": "model"}]})
        bodies.append(json.loads(request.content))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content='data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
        )

    async def run() -> None:
        owner = uuid4()
        transport = httpx2.MockTransport(upstream)
        app, store, slots = _make_app(tmp_path, owner_id=owner, transport=transport)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            headers = {"x-test-auth": "owner", "origin": ORIGIN}
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "live",
                    "endpoint": "https://llm.example.test/v1",
                    "capability_models": {"llm": "model"},
                },
            )
            assert created.status_code == 201
            provider_id = created.json()["id"]
            path = f"/api/v1/providers/{provider_id}"

            async def router():
                return await build_router_from_provider_store(
                    store,
                    owner,
                    slot_root=slots,
                    transport=transport,
                    initialize_missing_slots=True,
                )

            previous = await router()
            settings = {
                "supports_streaming": True,
                "supports_usage_reporting": False,
                "supports_remote_cancel": False,
            }
            assert (
                await client.patch(path, json={"capability_settings": settings})
            ).status_code == 401
            assert (
                await client.patch(
                    path,
                    headers={"x-test-auth": "owner"},
                    json={"capability_settings": settings},
                )
            ).status_code == 403
            for invalid in (
                {"supports_remote_cancel": True},
                {"supports_usage_reporting": "false"},
                {"invented_capability": True},
            ):
                assert (
                    await client.patch(
                        path, headers=headers, json={"capability_settings": invalid}
                    )
                ).status_code == 422
            changed = await client.patch(
                path, headers=headers, json={"capability_settings": settings}
            )
            assert changed.status_code == 200
            assert changed.json()["policy_version"] > created.json()["policy_version"]
            assert changed.json()["capability"]["last_test_status"] == "untested"
            assert (await client.post(path + "/test", headers=headers)).json()[
                "status"
            ] == "ok"
            fetched = await client.get("/api/v1/providers", headers=headers)
            item = fetched.json()["items"][0]
            assert item["capability"]["settings"] == settings
            assert item["capability"]["text_models"] == ["model"]
            assert item["capability"]["last_test_status"] == "ok"

            def request():
                return LLMRequest(uuid4(), "model", (LLMMessage("user", "synthetic"),))

            # An already constructed request keeps its snapshot; the next reads new settings.
            _ = [event async for event in previous.stream(request())]
            current = await router()
            _ = [event async for event in current.stream(request())]
            assert bodies[0]["stream_options"] == {"include_usage": True}
            assert "stream_options" not in bodies[1]
            settings["supports_streaming"] = False
            assert (
                await client.patch(
                    path, headers=headers, json={"capability_settings": settings}
                )
            ).status_code == 200
            disabled = await router()
            with pytest.raises(UnsupportedLLMModel):
                _ = [event async for event in disabled.stream(request())]
            assert len(bodies) == 2
            assert (await client.get(path + "/slot", headers=headers)).json()[
                "lifecycle_state"
            ] == "idle"
            # Omitted settings on an unrelated edit retain manual choices.
            assert (
                await client.patch(path, headers=headers, json={"timeout_seconds": 20})
            ).json()["capability"]["settings"] == settings
            assert (await store.list_audit(owner))[0].action == "provider.updated"

    asyncio.run(run())


def _make_cipher() -> ChatCipher:
    return ChatCipher({1: secrets.token_bytes(32)}, active_version=1)


def _make_app(
    tmp_path: Path,
    *,
    owner_id: UUID,
    transport: httpx2.AsyncBaseTransport | None = None,
    validator: SafeDestinationValidator | None = None,
    allow_private_network: bool = False,
) -> tuple[FastAPI, InMemoryProviderStore, Path]:
    async def authorize(request) -> UUID:
        if request.headers.get("x-test-auth") != "owner":
            from starlette.exceptions import HTTPException

            raise HTTPException(401)
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    store = InMemoryProviderStore(_make_cipher())
    slot_root = tmp_path / "slots"
    slot_root.mkdir()
    install_providers(
        app,
        authorize=authorize,
        origin=ORIGIN,
        store=store,
        settings=ProviderAPISettings(
            slot_root=slot_root,
            allow_private_network=allow_private_network,
        ),
        transport=transport,
    )
    if validator is not None:
        app.state.decision_runtime = DecisionProviderRuntime(
            transport=transport, validator=validator
        )
    return app, store, slot_root


def test_provider_queue_configuration_round_trips_and_validates(tmp_path: Path) -> None:
    async def run() -> None:
        app, _, _ = _make_app(tmp_path, owner_id=uuid4())
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=ORIGIN,
            headers={"x-test-auth": "owner", "origin": ORIGIN},
        ) as client:
            source = {
                "provider_key": "default",
                "endpoint": "https://default.example.test/v1",
            }
            default = await client.post("/api/v1/providers", json=source)
            assert default.status_code == 201
            assert default.json()["queue"] == {"concurrency": 1, "buffer_size": 20}

            custom = await client.post(
                "/api/v1/providers",
                json={
                    "provider_key": "custom",
                    "endpoint": "https://custom.example.test/v1",
                    "queue": {"concurrency": 3, "buffer_size": 7},
                },
            )
            assert custom.status_code == 201
            provider_id = custom.json()["id"]
            path = f"/api/v1/providers/{provider_id}"
            changed = await client.patch(path, json={"queue": {"buffer_size": 0}})
            assert changed.status_code == 200
            assert changed.json()["queue"] == {"concurrency": 3, "buffer_size": 0}
            assert changed.json()["max_concurrent_requests"] == 1

            for invalid in (
                {"concurrency": 0},
                {"buffer_size": -1},
                {"concurrency": "2"},
                {"buffer_size": True},
            ):
                rejected = await client.patch(path, json={"queue": invalid})
                assert rejected.status_code == 422

            listed = await client.get("/api/v1/providers")
            assert {
                item["provider_key"]: item["queue"] for item in listed.json()["items"]
            } == {
                "default": {"concurrency": 1, "buffer_size": 20},
                "custom": {"concurrency": 3, "buffer_size": 0},
            }

    asyncio.run(run())


def test_unified_provider_crud_write_only_secret_and_guards(tmp_path: Path) -> None:
    async def run() -> None:
        owner_id = uuid4()
        app, store, _ = _make_app(tmp_path, owner_id=owner_id)
        secret_value = "sk-write-only-super-secret-42"

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=ORIGIN,
        ) as client:
            unauth = await client.get("/api/v1/providers")
            assert unauth.status_code == 401

            headers = {"x-test-auth": "owner", "origin": ORIGIN}

            # Non-AI capabilities like search/weather/notification are rejected (MCP/env only).
            bad_non_ai = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "bad-search",
                    "endpoint": "https://search.example.test/v1",
                    "capabilities": ["search"],
                },
            )
            assert bad_non_ai.status_code == 422

            # Parallel concurrency > 1 is rejected.
            bad_parallel = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "parallel-bad",
                    "endpoint": "https://llm.example.test/v1",
                    "capabilities": ["llm"],
                    "api_key": secret_value,
                    "max_concurrent_requests": 2,
                },
            )
            assert bad_parallel.status_code == 422

            # SSRF endpoint is rejected before saving.
            ssrf = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "ssrf-bad",
                    "endpoint": "http://169.254.169.254/latest/meta-data",
                    "capabilities": ["llm"],
                    "api_key": secret_value,
                },
            )
            assert ssrf.status_code == 422

            # Register one unified OpenAI-compatible source serving LLM + STT + TTS + Embedding.
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "homelab-ai",
                    "endpoint": "https://llm.example.test/v1/",
                    "capabilities": ["llm", "stt", "tts", "embedding"],
                    "api_key": secret_value,
                    "is_default": True,
                    "usage_policy": {
                        "mode": "unlimited",
                        "metric": "requests",
                        "window": "day",
                    },
                },
            )
            assert created.status_code == 201
            assert created.headers.get("cache-control") == "no-store"
            body = created.json()
            assert secret_value not in created.text
            assert body["has_secret"] is True
            assert body["secret_ref"] == "secret://provider/homelab-ai"
            assert body["endpoint"] == "https://llm.example.test/v1"
            assert body["capabilities"] == ["llm", "stt", "tts", "embedding"]
            assert body["capability_models"] == {}
            assert body["max_concurrent_requests"] == 1
            provider_id = UUID(body["id"])

            assert await store.read_secret(owner_id, provider_id) == secret_value

            # Second LLM source with identical endpoint+key is rejected to prevent concurrency bypass.
            dup_key = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "second-bypass-attempt",
                    "endpoint": "https://llm.example.test/v1",
                    "capabilities": ["llm"],
                    "api_key": secret_value,
                    "fallback_order": 1,
                },
            )
            assert dup_key.status_code == 409
            assert dup_key.json()["code"] == "duplicate_key_scope"
            assert secret_value not in dup_key.text

            # Production API rejects mock adapter_type.
            bad_mock = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "mock-not-allowed",
                    "adapter_type": "mock",
                    "endpoint": "https://llm.example.test/v1",
                    "capabilities": ["llm"],
                },
            )
            assert bad_mock.status_code == 422

            listed = await client.get("/api/v1/providers", headers=headers)
            assert listed.status_code == 200
            assert secret_value not in listed.text
            assert len(listed.json()["items"]) == 1
            assert listed.json()["items"][0]["capability"]["schema_version"] == 1
            assert listed.json()["implemented_capabilities"] == [
                "llm",
                "stt",
                "tts",
                "embedding",
            ]
            assert listed.json()["personal_single_slot_enforced"] is True

            audits = await store.list_audit(owner_id)
            assert len(audits) == 1
            assert audits[0].action == "provider.created"
            assert secret_value not in audits[0].model_dump_json()

    asyncio.run(run())


def test_explicit_server_side_connectivity_test_and_multi_model_binding(
    tmp_path: Path,
) -> None:
    seen_auth: list[str] = []

    async def upstream(request: httpx2.Request) -> httpx2.Response:
        seen_auth.append(request.headers.get("authorization", ""))
        if str(request.url) == "https://llm.example.test/v1/models":
            return httpx2.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "qwen-2.5"},
                        {"id": "whisper-1"},
                        {"id": "bge-m3"},
                    ],
                },
            )
        return httpx2.Response(401, json={"error": {"message": "bad sk-fail-999"}})

    async def run() -> None:
        owner_id = uuid4()
        app, _, _ = _make_app(
            tmp_path, owner_id=owner_id, transport=httpx2.MockTransport(upstream)
        )
        headers = {"x-test-auth": "owner", "origin": ORIGIN}

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=ORIGIN,
        ) as client:
            ok_provider = (
                await client.post(
                    "/api/v1/providers",
                    headers=headers,
                    json={
                        "provider_key": "compat-unified",
                        "endpoint": "https://llm.example.test/v1",
                        "capabilities": ["llm", "stt", "embedding"],
                        "api_key": "sk-good-123",
                    },
                )
            ).json()

            test_ok = await client.post(
                f"/api/v1/providers/{ok_provider['id']}/test", headers=headers
            )
            assert test_ok.status_code == 200
            result = test_ok.json()
            assert result["status"] == "ok"
            assert set(result["models"]) == {"qwen-2.5", "whisper-1", "bge-m3"}
            assert result["implemented_capabilities"] == ["llm", "stt", "embedding"]
            assert result["supports_streaming"] is True
            assert result["supports_remote_cancel"] is False
            assert seen_auth == ["Bearer sk-good-123"]
            assert "sk-good-123" not in test_ok.text

            # Bind per-capability models on the single source without overwriting secret.
            patched = await client.patch(
                f"/api/v1/providers/{ok_provider['id']}",
                headers=headers,
                json={
                    "capability_models": {
                        "llm": "qwen-2.5",
                        "stt": "whisper-1",
                        "embedding": "bge-m3",
                    }
                },
            )
            assert patched.status_code == 200
            assert patched.json()["capability_models"] == {
                "llm": "qwen-2.5",
                "stt": "whisper-1",
                "embedding": "bge-m3",
            }
            assert patched.json()["has_secret"] is True

            # Auth-failing endpoint returns structured error_code without leaking secret.
            bad_provider = (
                await client.post(
                    "/api/v1/providers",
                    headers=headers,
                    json={
                        "provider_key": "compat-bad-auth",
                        "endpoint": "https://bad.example.test/v1",
                        "capabilities": ["llm"],
                        "api_key": "sk-fail-999",
                    },
                )
            ).json()
            test_bad = await client.post(
                f"/api/v1/providers/{bad_provider['id']}/test", headers=headers
            )
            assert test_bad.status_code == 200
            assert test_bad.json()["status"] == "error"
            assert test_bad.json()["error_code"] == "auth_failed"
            assert "sk-fail-999" not in test_bad.text

    asyncio.run(run())


def test_operator_slot_inspection_release_and_usage_ledger_api(tmp_path: Path) -> None:
    async def run() -> None:
        owner_id = uuid4()
        app, store, slot_root = _make_app(tmp_path, owner_id=owner_id)
        headers = {"x-test-auth": "owner", "origin": ORIGIN}

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=ORIGIN,
        ) as client:
            created = (
                await client.post(
                    "/api/v1/providers",
                    headers=headers,
                    json={
                        "provider_key": "slot-check",
                        "endpoint": "https://llm.example.test/v1",
                        "capabilities": ["llm"],
                        "api_key": "sk-slot-key",
                    },
                )
            ).json()
            pid = UUID(created["id"])

            slot_store = LLMSlotStore.initialize(
                slot_root / str(pid), subscription_id=pid
            )
            gateway = LLMGateway(
                MockLLMProvider(model="m", deltas=("hi",), failure=LLMTimeout),
                slot_store=slot_store,
                timeout_seconds=2,
            )
            req = LLMRequest(uuid4(), "m", (LLMMessage("user", "test"),))
            with pytest.raises(LLMTimeout):
                async for _ in gateway.stream(req):
                    pass

            slot_resp = await client.get(
                f"/api/v1/providers/{pid}/slot", headers=headers
            )
            assert slot_resp.status_code == 200
            slot_data = slot_resp.json()
            assert slot_data["lifecycle_state"] == "unknown"
            assert slot_data["request_id"] == str(req.request_id)
            assert slot_data["owner_epoch"] == 1

            bad_release = await client.post(
                f"/api/v1/providers/{pid}/slot/release",
                headers=headers,
                json={
                    "request_id": str(req.request_id),
                    "expected_epoch": 999,
                    "reason": "stale attempt",
                },
            )
            assert bad_release.status_code == 409

            good_release = await client.post(
                f"/api/v1/providers/{pid}/slot/release",
                headers=headers,
                json={
                    "request_id": str(req.request_id),
                    "expected_epoch": 1,
                    "reason": "verified upstream request ended",
                },
            )
            assert good_release.status_code == 200
            assert good_release.json()["lifecycle_state"] == "idle"
            assert good_release.json()["owner_epoch"] == 2
            audits = await store.list_audit(owner_id)
            release_audit = next(
                a for a in audits if a.action == "slot.operator_released"
            )
            assert release_audit.metadata["reason"] == "verified upstream request ended"
            assert release_audit.metadata["previous_epoch"] == 1
            assert release_audit.metadata["new_epoch"] == 2

            await store.record_usage(
                owner_id,
                UsageRecord(
                    provider_id=pid,
                    provider_key="slot-check",
                    request_id=req.request_id,
                    model="m",
                    outcome="timeout",
                    error_code="timeout",
                    prompt_tokens=10,
                    completion_tokens=2,
                    total_tokens=12,
                    measured=False,
                    latency_ms=2001,
                    ttft_ms=120,
                    estimated_cost=0.001,
                    currency="USD",
                    soft_limit_warning=False,
                    occurred_at=datetime.now(UTC),
                ),
            )
            usage = await client.get("/api/v1/providers/usage", headers=headers)
            assert usage.status_code == 200
            u_data = usage.json()
            assert u_data["total_requests"] == 1
            assert u_data["timeout_count"] == 1
            assert u_data["estimated_tokens"] == 12
            assert len(u_data["recent"]) == 1
            assert "sk-slot-key" not in json.dumps(u_data)

    asyncio.run(run())


def test_operator_release_audit_failure_uses_durable_receipt_and_reconciles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
    from pda_logging.testing import MemoryCaptureSink

    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(
            level="debug",
            stream=io.StringIO(),
            extra_sinks=[sink],
        )
    )
    try:

        async def run() -> None:
            owner_id = uuid4()
            app, store, slot_root = _make_app(tmp_path, owner_id=owner_id)
            headers = {"x-test-auth": "owner", "origin": ORIGIN}
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url=ORIGIN,
            ) as client:
                created = (
                    await client.post(
                        "/api/v1/providers",
                        headers=headers,
                        json={
                            "provider_key": "slot-audit-failure",
                            "endpoint": "https://llm.example.test/v1",
                            "capabilities": ["llm"],
                            "api_key": "sk-slot-audit-key",
                        },
                    )
                ).json()
                pid = UUID(created["id"])

                slot_store = LLMSlotStore.initialize(
                    slot_root / str(pid), subscription_id=pid
                )
                gateway = LLMGateway(
                    MockLLMProvider(model="m", deltas=("hi",), failure=LLMTimeout),
                    slot_store=slot_store,
                    timeout_seconds=2,
                )
                req = LLMRequest(uuid4(), "m", (LLMMessage("user", "test"),))
                with pytest.raises(LLMTimeout):
                    async for _ in gateway.stream(req):
                        pass

                original_append = store.append_audit
                attempts = {"count": 0}

                async def flaky_append(owner, event):
                    attempts["count"] += 1
                    if attempts["count"] == 1:
                        raise RuntimeError("synthetic audit storage failure")
                    await original_append(owner, event)

                monkeypatch.setattr(store, "append_audit", flaky_append)

                released = await client.post(
                    f"/api/v1/providers/{pid}/slot/release",
                    headers=headers,
                    json={
                        "request_id": str(req.request_id),
                        "expected_epoch": 1,
                        "reason": "verified upstream request ended",
                    },
                )
                assert released.status_code == 200, released.text
                # Current slot state is authoritative even when audit failed.
                assert released.json()["lifecycle_state"] == "idle"
                assert released.json()["owner_epoch"] == 2
                assert attempts["count"] == 1

                audits = await store.list_audit(owner_id)
                assert [audit.action for audit in audits] == ["provider.created"]
                assert sink.find(event="audit.write_failed")
                receipt_path = slot_root / "slot_audit_receipts.jsonl"
                assert receipt_path.is_file()

                # A fresh service instance sees the durable pending receipt.
                service = ProviderService(
                    store, settings=ProviderAPISettings(slot_root=slot_root)
                )
                summary = await service.reconcile_slot_audit_receipts()
                assert summary.reconciled == 1
                assert summary.failed == 0
                assert summary.skipped == 0
                audits = await store.list_audit(owner_id)
                release_audits = [
                    audit
                    for audit in audits
                    if audit.action == "slot.operator_released"
                ]
                assert len(release_audits) == 1
                assert (
                    release_audits[0].metadata["reason"]
                    == "verified upstream request ended"
                )
                assert release_audits[0].metadata["previous_epoch"] == 1
                assert release_audits[0].metadata["new_epoch"] == 2

                # Reconcile is idempotent and never re-runs slot release.
                again = await service.reconcile_slot_audit_receipts()
                assert again.reconciled == 0
                assert again.failed == 0
                audits = await store.list_audit(owner_id)
                assert (
                    len(
                        [
                            audit
                            for audit in audits
                            if audit.action == "slot.operator_released"
                        ]
                    )
                    == 1
                )
                slot_resp = await client.get(
                    f"/api/v1/providers/{pid}/slot", headers=headers
                )
                assert slot_resp.json()["lifecycle_state"] == "idle"
                assert slot_resp.json()["owner_epoch"] == 2
                assert slot_resp.json()["request_id"] is None

        asyncio.run(run())
    finally:
        shutdown_logging(timeout=2.0)


def test_provider_update_audit_records_changed_field_names_and_previous_version(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        owner_id = uuid4()
        app, store, _ = _make_app(tmp_path, owner_id=owner_id)
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=ORIGIN,
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "audit-fields",
                    "endpoint": "https://llm.example.test/v1",
                    "capabilities": ["llm"],
                    "api_key": "sk-audit-original",
                },
            )
            assert created.status_code == 201
            provider_id = created.json()["id"]
            patched = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={
                    "timeout_seconds": 30,
                    "enabled": False,
                    "api_key": "sk-audit-rotated",
                },
            )
            assert patched.status_code == 200, patched.text
            audits = await store.list_audit(owner_id)
            updated = next(a for a in audits if a.action == "provider.updated")
            changed = set(updated.metadata["changed_fields"].split(","))
            assert changed == {"timeout_seconds", "enabled", "api_key"}
            assert (
                updated.metadata["previous_version"]
                == created.json()["policy_version"]
            )
            assert (
                updated.metadata["policy_version"] == patched.json()["policy_version"]
            )
            serialized = updated.model_dump_json()
            assert "sk-audit-original" not in serialized
            assert "sk-audit-rotated" not in serialized

    asyncio.run(run())


def test_provider_speech_options_persist_through_api(tmp_path: Path) -> None:
    async def run():
        owner = uuid4()
        app, _, _ = _make_app(tmp_path, owner_id=owner)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            headers = {"x-test-auth": "owner", "origin": ORIGIN}
            response = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "speech",
                    "endpoint": "https://speech.example.test/v1",
                    "capabilities": ["stt", "tts"],
                    "capability_models": {
                        "stt": "whisper-1",
                        "tts": "tts-1",
                    },
                    "speech_options": {
                        "stt": {"language": "en"},
                    },
                },
            )
            assert response.status_code == 201
            provider_id = response.json()["id"]
            created_options = response.json()["speech_options"]
            assert created_options == {
                "schema_version": 1,
                "stt": {"language": "en"},
            }
            update = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={
                    "speech_options": {
                        "stt": {"language": "ko"},
                    }
                },
            )
            assert update.status_code == 200
            updated_options = update.json()["speech_options"]
            assert updated_options == {
                "schema_version": 1,
                "stt": {"language": "ko"},
            }
            preserved = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={"enabled": False},
            )
            assert preserved.json()["speech_options"] == updated_options
            tts_only = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "tts-only",
                    "endpoint": "https://speech.example.test/v1",
                    "capabilities": ["tts"],
                    "capability_models": {"tts": "tts-1"},
                },
            )
            assert tts_only.status_code == 201
            assert tts_only.json()["speech_options"] == {
                "schema_version": 1,
                "stt": None,
            }

    asyncio.run(run())


def test_speech_option_models_accept_dotted_language_subtags_and_reject_tts() -> None:
    options = ProviderSpeechOptions.model_validate(
        {
            "schema_version": 1,
            "stt": {"language": "zh-yue"},
        }
    )
    assert options.stt == STTSpeechOptions(language="zh-yue")
    with pytest.raises(ValidationError):
        ProviderSpeechOptions.model_validate(
            {"schema_version": 1, "tts": {"voice": "nova", "style": "calm"}}
        )
    for language in ("ko", "en", "yue", "zh-yue", "zh-CN", "cmn-Hans-CN"):
        assert STTSpeechOptions(language=language).language == language
    assert STTSpeechOptions().language == "ko"
    for bad_language in ("e", "toolonglanguage", "zh--yue", "ko-KR!", "a" * 33):
        with pytest.raises(ValidationError):
            STTSpeechOptions(language=bad_language)


def test_provider_dotted_language_persists_through_api(tmp_path: Path) -> None:
    async def run() -> None:
        owner = uuid4()
        app, _, _ = _make_app(tmp_path, owner_id=owner)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            headers = {"x-test-auth": "owner", "origin": ORIGIN}
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "aliyun-speech",
                    "endpoint": "https://speech.example.test/v1",
                    "capabilities": ["stt", "tts"],
                    "capability_models": {"stt": "whisper-1", "tts": "cosyvoice-v3"},
                    "speech_options": {
                        "stt": {"language": "zh-yue"},
                    },
                },
            )
            assert created.status_code == 201
            provider_id = created.json()["id"]
            assert created.json()["speech_options"]["stt"]["language"] == "zh-yue"

            listed = await client.get("/api/v1/providers", headers=headers)
            assert listed.status_code == 200
            stored = next(
                item for item in listed.json()["items"] if item["id"] == provider_id
            )
            assert stored["speech_options"]["stt"]["language"] == "zh-yue"

            patched = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={
                    "speech_options": {
                        "stt": {"language": "cmn-Hans-CN"},
                    }
                },
            )
            assert patched.status_code == 200
            assert patched.json()["speech_options"]["stt"]["language"] == "cmn-Hans-CN"

            rejected = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={"speech_options": {"stt": {"language": "bad language"}}},
            )
            assert rejected.status_code == 422
            refreshed = await client.get("/api/v1/providers", headers=headers)
            stored = next(
                item for item in refreshed.json()["items"] if item["id"] == provider_id
            )
            assert stored["speech_options"]["stt"]["language"] == "cmn-Hans-CN"

    asyncio.run(run())


def test_provider_write_records_revalidate_speech_options() -> None:
    invalid = ProviderSpeechOptions.model_construct(
        schema_version=1,
        stt=STTSpeechOptions.model_construct(language="bad language"),
    )
    with pytest.raises(ValidationError):
        ProviderCreateRecord(
            provider_key="bad-language",
            adapter_type="openai_compatible",
            endpoint="https://speech.example.test/v1",
            capabilities=["stt"],
            capability_models={"stt": "whisper-1"},
            api_key=None,
            key_scope_hash=None,
            timeout_seconds=60.0,
            is_default=False,
            enabled=True,
            allow_fallback=False,
            fallback_order=0,
            usage_policy=UsagePolicyConfig(mode="unlimited"),
            speech_options=invalid,
        )
    with pytest.raises(ValidationError):
        ProviderUpdateRecord(speech_options=invalid)
    valid = ProviderUpdateRecord(
        speech_options=ProviderSpeechOptions(stt=STTSpeechOptions(language="zh-yue"))
    )
    assert valid.speech_options is not None
    assert valid.speech_options.stt is not None
    assert valid.speech_options.stt.language == "zh-yue"


def test_partial_capability_patch_preserves_omitted_flags(tmp_path: Path) -> None:
    async def run() -> None:
        owner = uuid4()
        app, store, _ = _make_app(tmp_path, owner_id=owner)
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "partial",
                    "endpoint": "https://llm.example.test/v1",
                },
            )
            assert created.status_code == 201
            path = f"/api/v1/providers/{created.json()['id']}"
            for patch, expected in [
                (
                    {"supports_streaming": False},
                    {
                        "supports_streaming": False,
                        "supports_usage_reporting": True,
                        "supports_remote_cancel": False,
                    },
                ),
                (
                    {"supports_usage_reporting": False},
                    {
                        "supports_streaming": False,
                        "supports_usage_reporting": False,
                        "supports_remote_cancel": False,
                    },
                ),
                (
                    {},
                    {
                        "supports_streaming": False,
                        "supports_usage_reporting": False,
                        "supports_remote_cancel": False,
                    },
                ),
                (
                    {"supports_usage_reporting": True},
                    {
                        "supports_streaming": False,
                        "supports_usage_reporting": True,
                        "supports_remote_cancel": False,
                    },
                ),
            ]:
                response = await client.patch(
                    path, headers=headers, json={"capability_settings": patch}
                )
                assert response.status_code == 200
                assert response.json()["capability"]["settings"] == expected
                saved = await store.get_provider(owner, UUID(created.json()["id"]))
                assert saved.capability.settings.model_dump() == expected

    asyncio.run(run())


def test_disabled_provider_test_is_rejected_without_upstream_and_enabled_runs(
    tmp_path: Path,
) -> None:
    requests: list[httpx2.Request] = []

    def upstream(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200,
            json={"object": "list", "data": [{"id": "model"}]},
        )

    async def run() -> None:
        owner = uuid4()
        app, _, _ = _make_app(
            tmp_path,
            owner_id=owner,
            transport=httpx2.MockTransport(upstream),
        )
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "disabled-provider",
                    "endpoint": "https://llm.example.test/v1",
                    "capabilities": ["llm"],
                    "api_key": "sk-disabled-123",
                    "enabled": False,
                },
            )
            assert created.status_code == 201
            provider_id = created.json()["id"]
            path = f"/api/v1/providers/{provider_id}"

            blocked = await client.post(path + "/test", headers=headers)
            assert blocked.status_code == 409
            assert blocked.json()["code"] == "provider_disabled"
            assert (
                blocked.json()["message"]
                == "비활성화된 Provider는 테스트할 수 없습니다. Provider를 활성화한 뒤 다시 테스트해 주세요."
            )
            assert requests == []

            enabled = await client.patch(path, headers=headers, json={"enabled": True})
            assert enabled.status_code == 200
            assert enabled.json()["enabled"] is True
            tested = await client.post(path + "/test", headers=headers)
            assert tested.status_code == 200
            assert tested.json()["status"] == "ok"
            assert len(requests) == 1

    asyncio.run(run())


def test_decision_provider_registration_crud_test_and_runtime(tmp_path: Path) -> None:
    from pda_decision_providers.model import (
        CanonicalDecisionRequest,
        DecisionOutcome,
        DecisionSubject,
        DecisionTarget,
    )

    seen: list[httpx2.Request] = []

    async def upstream(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if (
            request.method == "GET"
            and str(request.url) == "https://decisions.example.test"
        ):
            return httpx2.Response(200, json={"status": "ok"})
        if (
            request.method == "POST"
            and str(request.url)
            == "https://decisions.example.test/v1/decisions:evaluate"
        ):
            return httpx2.Response(
                200,
                json={
                    "decision_id": "dec-1",
                    "model_version": "1.0.0",
                    "outcome": "BLOCK",
                    "score": 0.9,
                    "reasons": [
                        {"code": "PROMPT_INJECTION", "description": "detected"}
                    ],
                    "latency_ms": 5,
                },
            )
        return httpx2.Response(503, json={"error": {"message": "unavailable"}})

    async def run() -> None:
        owner = uuid4()
        app, store, _ = _make_app(
            tmp_path,
            owner_id=owner,
            transport=httpx2.MockTransport(upstream),
            validator=_public_validator(),
        )
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "decision-rest",
                    "adapter_type": "rest_decisions_v1",
                    "endpoint": "https://decisions.example.test",
                    "capabilities": ["decision"],
                    "api_key": "decision-secret-token",
                    "timeout_seconds": 2,
                    "decision_options": {
                        "path": "/v1/decisions",
                        "evaluate_mode": "evaluate",
                        "auth_type": "bearer_token",
                        "fallback_strategy": "default_outcome",
                        "default_outcome": "MANUAL_REVIEW",
                        "shadow_provider_key": "decision-shadow",
                        "pii_features": ["email"],
                        "model_routes": ["mcp-filter"],
                    },
                },
            )
            assert created.status_code == 201, created.text
            body = created.json()
            assert body["adapter_type"] == "rest_decisions_v1"
            assert body["capabilities"] == ["decision"]
            assert body["decision_options"] == {
                "path": "/v1/decisions",
                "health_path": None,
                "evaluate_mode": "evaluate",
                "auth_type": "bearer_token",
                "ca_cert_path": None,
                "client_cert_path": None,
                "client_key_path": None,
                "fallback_strategy": "default_outcome",
                "default_outcome": "MANUAL_REVIEW",
                "secondary_provider_key": None,
                "shadow_provider_key": "decision-shadow",
                "pii_features": ["email"],
                "model_routes": ["mcp-filter"],
            }
            assert body["has_secret"] is True
            assert "decision-secret-token" not in created.text
            provider_id = body["id"]

            runtime = app.state.decision_runtime
            assert runtime.client.provider_ids == ("decision-rest",)
            request = CanonicalDecisionRequest(
                target=DecisionTarget(
                    provider_id="unknown-route", model_id="mcp-filter"
                ),
                subject=DecisionSubject(entity_type="mcp_item", entity_id="42"),
                features={"riskScore": 0.8},
            )
            response = await runtime.client.evaluate(request)
            assert response.outcome is DecisionOutcome.BLOCK
            assert seen[-1].headers["authorization"] == "Bearer decision-secret-token"
            assert (
                str(seen[-1].url)
                == "https://decisions.example.test/v1/decisions:evaluate"
            )
            assert json.loads(seen[-1].content)["context"]["risk_score"] == 0.8

            tested = await client.post(
                f"/api/v1/providers/{provider_id}/test", headers=headers
            )
            assert tested.status_code == 200, tested.text
            result = tested.json()
            assert result["status"] == "ok"
            assert result["models"] == []
            assert result["implemented_capabilities"] == []
            assert result["supports_streaming"] is False

            listed = await client.get("/api/v1/providers", headers=headers)
            item = listed.json()["items"][0]
            assert item["decision_options"]["path"] == "/v1/decisions"
            assert item["capability"]["last_test_status"] == "ok"

            updated = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={
                    "decision_options": {
                        "path": "/v1/decisions",
                        "evaluate_mode": "record",
                        "auth_type": "service_token",
                        "fallback_strategy": "fail_fast",
                        "default_outcome": "ALLOW",
                    },
                    "queue": {"concurrency": 2, "buffer_size": 5},
                },
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["decision_options"]["evaluate_mode"] == "record"
            assert updated.json()["decision_options"]["auth_type"] == "service_token"
            assert updated.json()["queue"] == {"concurrency": 2, "buffer_size": 5}
            assert runtime.client.provider_ids == ("decision-rest",)

            partial = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={"decision_options": {"shadow_provider_key": "decision-shadow-2"}},
            )
            assert partial.status_code == 200, partial.text
            partial_options = partial.json()["decision_options"]
            assert partial_options["shadow_provider_key"] == "decision-shadow-2"
            assert partial_options["evaluate_mode"] == "record"
            assert partial_options["auth_type"] == "service_token"
            assert partial_options["fallback_strategy"] == "fail_fast"
            assert partial_options["default_outcome"] == "ALLOW"
            assert partial_options["model_routes"] == ["mcp-filter"]

            disabled = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={"enabled": False},
            )
            assert disabled.status_code == 200
            assert runtime.client.provider_ids == ()

            deleted = await client.delete(
                f"/api/v1/providers/{provider_id}", headers=headers
            )
            assert deleted.status_code == 204
            assert await store.list_providers(owner) == []

            # Invalid combinations are rejected before persistence.
            bad_caps = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "bad-caps",
                    "endpoint": "https://llm.example.test/v1",
                    "capabilities": ["decision"],
                },
            )
            assert bad_caps.status_code == 422
            bad_options = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "bad-options",
                    "endpoint": "https://llm.example.test/v1",
                    "capabilities": ["llm"],
                    "decision_options": {"path": "/v1/decisions"},
                },
            )
            assert bad_options.status_code == 422
            bad_decision_caps = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "bad-decision-caps",
                    "adapter_type": "rest_decisions_v1",
                    "endpoint": "https://decisions.example.test",
                    "capabilities": ["llm"],
                },
            )
            assert bad_decision_caps.status_code == 422
            bad_systemone_mode = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "bad-systemone-mode",
                    "adapter_type": "typesafe_systemone_v1",
                    "endpoint": "https://decisions.example.test",
                    "decision_options": {"evaluate_mode": "record"},
                },
            )
            assert bad_systemone_mode.status_code == 422
            bad_mtls = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "bad-mtls",
                    "adapter_type": "rest_decisions_v1",
                    "endpoint": "https://decisions.example.test",
                    "decision_options": {"auth_type": "mtls"},
                },
            )
            assert bad_mtls.status_code == 422

    asyncio.run(run())


def test_decision_provider_defaults_use_adapter_path(tmp_path: Path) -> None:
    async def run() -> None:
        owner = uuid4()
        app, _, _ = _make_app(tmp_path, owner_id=owner, validator=_public_validator())
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            rest = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "decision-default-rest",
                    "adapter_type": "rest_decisions_v1",
                    "endpoint": "https://decisions.example.test",
                },
            )
            assert rest.status_code == 201, rest.text
            assert rest.json()["capabilities"] == ["decision"]
            assert rest.json()["decision_options"]["path"] == "/v1/decisions"

            systemone = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "decision-default-systemone",
                    "adapter_type": "typesafe_systemone_v1",
                    "endpoint": "https://decisions.example.test",
                },
            )
            assert systemone.status_code == 201, systemone.text
            assert systemone.json()["capabilities"] == ["decision"]
            assert (
                systemone.json()["decision_options"]["path"] == "/typesafe/v1/systemone"
            )

    asyncio.run(run())


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1",
        "https://10.0.0.1",
        "https://192.168.1.10",
        "https://[::1]",
        "https://localhost",
    ],
)
def test_decision_provider_rejects_private_endpoints_on_create(
    tmp_path: Path, endpoint: str
) -> None:
    async def run() -> None:
        owner = uuid4()
        app, store, _ = _make_app(tmp_path, owner_id=owner)
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "decision-unsafe",
                    "adapter_type": "rest_decisions_v1",
                    "endpoint": endpoint,
                },
            )
            assert created.status_code == 422, created.text
            assert created.json()["code"] == "endpoint_blocked"
            assert await store.list_providers(owner) == []

    asyncio.run(run())


def test_decision_provider_rejects_private_endpoint_on_update(tmp_path: Path) -> None:
    async def run() -> None:
        owner = uuid4()
        app, store, _ = _make_app(
            tmp_path, owner_id=owner, validator=_public_validator()
        )
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "decision-update",
                    "adapter_type": "rest_decisions_v1",
                    "endpoint": "https://decisions.example.test",
                },
            )
            assert created.status_code == 201, created.text
            provider_id = created.json()["id"]
            updated = await client.patch(
                f"/api/v1/providers/{provider_id}",
                headers=headers,
                json={"endpoint": "https://10.0.0.1"},
            )
            assert updated.status_code == 422, updated.text
            assert updated.json()["code"] == "endpoint_blocked"
            stored = await store.get_provider(owner, UUID(provider_id))
            assert stored.endpoint == "https://decisions.example.test"

    asyncio.run(run())


def test_decision_provider_test_rejects_persisted_private_endpoint(
    tmp_path: Path,
) -> None:
    from pda_persistence.providers import (
        DecisionProviderOptions,
        ProviderCreateRecord,
        UsagePolicyConfig,
    )

    async def run() -> None:
        owner = uuid4()
        calls: list[httpx2.Request] = []

        async def upstream(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            return httpx2.Response(200, json={"status": "ok"})

        app, store, _ = _make_app(
            tmp_path,
            owner_id=owner,
            transport=httpx2.MockTransport(upstream),
        )
        record = ProviderCreateRecord(
            provider_key="decision-private",
            adapter_type="rest_decisions_v1",
            endpoint="https://10.0.0.1",
            capabilities=["decision"],
            capability_models={},
            api_key="decision-token",
            key_scope_hash=None,
            timeout_seconds=2.0,
            is_default=False,
            enabled=True,
            allow_fallback=False,
            fallback_order=0,
            usage_policy=UsagePolicyConfig(),
            decision_options=DecisionProviderOptions(path="/v1/decisions"),
        )
        created = await store.create_provider(owner, record)
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            tested = await client.post(
                f"/api/v1/providers/{created.id}/test", headers=headers
            )
            assert tested.status_code == 200, tested.text
            result = tested.json()
            assert result["status"] == "error"
            assert result["error_code"] == "endpoint_blocked"
            assert calls == []

    asyncio.run(run())


def test_provider_test_reports_unresolved_host_code(tmp_path: Path) -> None:
    from pda_providers.llm import LLMEndpointBlocked

    async def run() -> None:
        owner = uuid4()

        def upstream(_: httpx2.Request) -> httpx2.Response:
            raise LLMEndpointBlocked(
                "Provider host could not be resolved",
                code="endpoint_unresolved",
            )

        app, _store, _ = _make_app(
            tmp_path, owner_id=owner, transport=httpx2.MockTransport(upstream)
        )
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "unresolved-host",
                    "endpoint": "https://api.example.invalid/v1",
                    "capabilities": ["llm"],
                    "capability_models": {"llm": "model"},
                    "api_key": "secret",
                },
            )
            assert created.status_code == 201, created.text
            tested = await client.post(
                f"/api/v1/providers/{created.json()['id']}/test",
                headers=headers,
            )
            assert tested.status_code == 200, tested.text
            result = tested.json()
            assert result["status"] == "error"
            assert result["error_code"] == "endpoint_unresolved"

    asyncio.run(run())


def test_server_config_and_provider_settings_default_to_private_network_blocked() -> (
    None
):
    from pda_persistence.env_config import ServerEnvConfig

    base = {
        "postgres_host": "db.example.test",
        "postgres_database": "app",
        "postgres_username": "u",
    }
    assert ServerEnvConfig.model_validate(base).allow_private_network is False
    assert (
        ServerEnvConfig.model_validate(
            {**base, "allow_private_network": True}
        ).allow_private_network
        is True
    )
    assert ProviderAPISettings().allow_private_network is False


def test_decision_provider_private_network_opt_in_enables_create_test_and_call(
    tmp_path: Path,
) -> None:
    from pda_decision_providers.model import (
        CanonicalDecisionRequest,
        DecisionOutcome,
        DecisionSubject,
        DecisionTarget,
    )

    async def run() -> None:
        owner = uuid4()
        calls: list[tuple[str, str]] = []

        async def upstream(request: httpx2.Request) -> httpx2.Response:
            calls.append((request.method, str(request.url)))
            if request.method == "GET":
                return httpx2.Response(200, json={"status": "ok"})
            return httpx2.Response(
                200,
                json={
                    "decision_id": "dec-private-1",
                    "model_version": "1.0.0",
                    "outcome": "BLOCK",
                    "score": 0.9,
                    "reasons": [{"code": "PRIVATE_RULE", "description": "blocked"}],
                },
            )

        app, _store, _ = _make_app(
            tmp_path,
            owner_id=owner,
            transport=httpx2.MockTransport(upstream),
            allow_private_network=True,
        )
        assert app.state.decision_runtime.allow_private_network is True
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "decision-private",
                    "adapter_type": "rest_decisions_v1",
                    "endpoint": "https://10.0.0.1",
                    "decision_options": {"path": "/v1/decisions"},
                },
            )
            assert created.status_code == 201, created.text
            provider_id = created.json()["id"]

            tested = await client.post(
                f"/api/v1/providers/{provider_id}/test", headers=headers
            )
            assert tested.status_code == 200, tested.text
            assert tested.json()["status"] == "ok"

            response = await app.state.decision_runtime.client.evaluate(
                CanonicalDecisionRequest(
                    target=DecisionTarget(
                        provider_id="decision-private",
                        model_id="private-model",
                        model_version="1.0.0",
                    ),
                    subject=DecisionSubject(
                        entity_type="mcp_item", entity_id="private-1"
                    ),
                    features={"riskScore": 0.9},
                    request_id="req-private",
                    trace_id="trace-private",
                    idempotency_key="idem-private",
                )
            )
            assert response.outcome is DecisionOutcome.BLOCK
            assert response.provider_id == "decision-private"

        assert calls == [
            ("GET", "https://10.0.0.1"),
            ("POST", "https://10.0.0.1/v1/decisions:evaluate"),
        ]

    asyncio.run(run())


@pytest.mark.parametrize("allow_private_network", [False, True])
def test_server_wiring_passes_allow_private_network_to_providers_not_mcp(
    tmp_path: Path,
    postgres_dsn: str,
    fake_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
    allow_private_network: bool,
) -> None:
    import pda_api.server as server_module
    from pda_mcp.manager import MCPManager

    captured: list[dict[str, object]] = []
    sentinel = object()

    def fake_build_transport(integration: object, **kwargs: object) -> object:
        del integration
        captured.append(kwargs)
        return sentinel

    monkeypatch.setattr(server_module, "build_transport", fake_build_transport)
    config = ServerEnvConfig.model_validate(
        {
            **postgres_fields(postgres_dsn),
            **redis_fields(fake_redis_url),
            "origin": "https://testserver",
            "timezone": "UTC",
            "chat_keys_ref": tmp_path / "chat-keys.json",
            "provider_keys_ref": tmp_path / "provider-keys.json",
            "provider_slot_root": tmp_path / "slots",
            "mcp_schedule_data_dir": tmp_path / "schedule",
            "vapid_keys_ref": tmp_path / "vapid-keys.json",
            "allow_private_network": allow_private_network,
        }
    )
    app = create_server_app(
        config,
        migrations_dir=ROOT / "migrations",
        config_path=tmp_path / "config.yaml",
    )
    with TestClient(app, base_url="https://testserver"):
        assert (
            app.state.providers_settings.allow_private_network is allow_private_network
        )
        assert app.state.decision_runtime.allow_private_network is allow_private_network
        manager = cast(MCPManager, app.state.mcp_manager)
        assert not hasattr(manager, "_allow_private_network")
        assert manager.transport_factory is not None
        result = manager.transport_factory(cast(Any, object()), None)
        assert result is sentinel
        assert "allow_private_network" not in captured[-1]


def test_decision_provider_health_path_round_trips_and_validates(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        owner = uuid4()
        app, _, _ = _make_app(tmp_path, owner_id=owner, validator=_public_validator())
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "provider_key": "decision-health",
                    "adapter_type": "rest_decisions_v1",
                    "endpoint": "https://decisions.example.test",
                    "decision_options": {"health_path": "/healthz"},
                },
            )
            assert created.status_code == 201, created.text
            assert created.json()["decision_options"]["health_path"] == "/healthz"
            provider_id = created.json()["id"]
            path = f"/api/v1/providers/{provider_id}"

            updated = await client.patch(
                path,
                headers=headers,
                json={"decision_options": {"health_path": "/readyz"}},
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["decision_options"]["health_path"] == "/readyz"
            assert updated.json()["decision_options"]["path"] == "/v1/decisions"

            cleared = await client.patch(
                path,
                headers=headers,
                json={"decision_options": {"health_path": "   "}},
            )
            assert cleared.status_code == 200, cleared.text
            assert cleared.json()["decision_options"]["health_path"] is None

            for invalid in (
                "healthz",
                "/health?probe=1",
                "/health#ready",
                "/health path",
            ):
                rejected = await client.patch(
                    path,
                    headers=headers,
                    json={"decision_options": {"health_path": invalid}},
                )
                assert rejected.status_code == 422, (invalid, rejected.text)

            fetched = await client.get("/api/v1/providers", headers=headers)
            item = next(
                entry for entry in fetched.json()["items"] if entry["id"] == provider_id
            )
            assert item["decision_options"]["health_path"] is None

    asyncio.run(run())
