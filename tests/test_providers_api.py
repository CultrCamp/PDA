import asyncio
import json
import secrets
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.provider_router import UsageRecord
from pda_api.main import create_app
from pda_api.providers import ProviderAPISettings, install_providers
from pda_persistence.providers import InMemoryProviderStore
from pda_persistence.settings import ChatCipher
from pda_providers.llm import LLMMessage, LLMRequest, LLMTimeout
from pda_providers.mock_llm import MockLLMProvider

ORIGIN = "https://companion.example.test"


def _make_cipher() -> ChatCipher:
    return ChatCipher({1: secrets.token_bytes(32)}, active_version=1)


def _make_app(
    tmp_path: Path,
    *,
    owner_id: UUID,
    transport: httpx2.AsyncBaseTransport | None = None,
    allowed_local_hosts: tuple[str, ...] = (),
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
            allowed_local_hosts=allowed_local_hosts,
            slot_root=slot_root,
        ),
        transport=transport,
    )
    return app, store, slot_root


def test_provider_crud_write_only_secret_and_duplicate_key_guard(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        owner_id = uuid4()
        app, store, _ = _make_app(tmp_path, owner_id=owner_id)
        secret_value = "sk-write-only-super-secret-42"

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url=ORIGIN,
        ) as client:
            # Unauthenticated access is denied.
            unauth = await client.get("/api/v1/providers")
            assert unauth.status_code == 401

            headers = {"x-test-auth": "owner", "origin": ORIGIN}

            # Parallel concurrency > 1 is rejected.
            bad_parallel = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "kind": "llm",
                    "provider_key": "parallel-bad",
                    "adapter_type": "openai_compatible",
                    "endpoint": "https://llm.example.test/v1",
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
                    "kind": "llm",
                    "provider_key": "ssrf-bad",
                    "adapter_type": "openai_compatible",
                    "endpoint": "http://169.254.169.254/latest/meta-data",
                    "api_key": secret_value,
                },
            )
            assert ssrf.status_code == 422

            # Create primary OpenAI-compatible LLM provider with write-only secret.
            created = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "kind": "llm",
                    "provider_key": "my-openai-source",
                    "adapter_type": "openai_compatible",
                    "endpoint": "https://llm.example.test/v1/",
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
            assert body["secret_ref"] == "secret://llm/my-openai-source"
            assert body["endpoint"] == "https://llm.example.test/v1"
            assert body["model_or_voice"] is None
            assert body["max_concurrent_requests"] == 1
            provider_id = UUID(body["id"])

            # Decrypted server-side only.
            assert await store.read_secret(owner_id, provider_id) == secret_value

            # Attempting to register a second LLM provider with the SAME endpoint+key is blocked.
            dup_key = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "kind": "llm",
                    "provider_key": "second-bypass-attempt",
                    "adapter_type": "openai_compatible",
                    "endpoint": "https://llm.example.test/v1",
                    "api_key": secret_value,
                    "fallback_order": 1,
                },
            )
            assert dup_key.status_code == 409
            assert dup_key.json()["code"] == "duplicate_key_scope"
            assert secret_value not in dup_key.text

            # Independent provider kind (e.g. stt) can be managed separately with write-only secret.
            stt = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "kind": "stt",
                    "provider_key": "openai-stt",
                    "adapter_type": "unimplemented",
                    "endpoint": "https://api.openai.com/v1",
                    "api_key": "sk-stt-secret",
                },
            )
            assert stt.status_code == 201
            assert "sk-stt-secret" not in stt.text
            assert stt.json()["has_secret"] is True

            # Production API rejects mock adapter_type.
            bad_mock = await client.post(
                "/api/v1/providers",
                headers=headers,
                json={
                    "kind": "llm",
                    "provider_key": "mock-not-allowed",
                    "adapter_type": "mock",
                    "endpoint": "https://llm.example.test/v1",
                },
            )
            assert bad_mock.status_code == 422

            # Listing never leaks secrets.
            listed = await client.get("/api/v1/providers", headers=headers)
            assert listed.status_code == 200
            assert secret_value not in listed.text
            assert "sk-stt-secret" not in listed.text
            assert len(listed.json()["items"]) == 2
            assert listed.json()["items"][0]["capability"]["schema_version"] == 1
            assert listed.json()["personal_single_slot_enforced"] is True

            # Append-only audit events recorded with zero secrets.
            audits = await store.list_audit(owner_id)
            assert len(audits) == 2
            assert {a.action for a in audits} == {"provider.created"}
            assert all(secret_value not in a.model_dump_json() for a in audits)

    asyncio.run(run())


def test_explicit_server_side_connectivity_test_and_unsupported_kind(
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
                    "data": [{"id": "qwen-2.5"}, {"id": "llama-3.3"}],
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
                        "kind": "llm",
                        "provider_key": "compat-ok",
                        "adapter_type": "openai_compatible",
                        "endpoint": "https://llm.example.test/v1",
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
            assert set(result["models"]) == {"qwen-2.5", "llama-3.3"}
            assert result["supports_streaming"] is True
            assert result["supports_remote_cancel"] is False
            assert seen_auth == ["Bearer sk-good-123"]
            assert "sk-good-123" not in test_ok.text

            # Select discovered model via PATCH without overwriting secret.
            patched = await client.patch(
                f"/api/v1/providers/{ok_provider['id']}",
                headers=headers,
                json={"model_or_voice": "qwen-2.5"},
            )
            assert patched.status_code == 200
            assert patched.json()["model_or_voice"] == "qwen-2.5"
            assert patched.json()["has_secret"] is True

            # Auth-failing endpoint returns structured error_code without leaking secret.
            bad_provider = (
                await client.post(
                    "/api/v1/providers",
                    headers=headers,
                    json={
                        "kind": "llm",
                        "provider_key": "compat-bad-auth",
                        "adapter_type": "openai_compatible",
                        "endpoint": "https://bad.example.test/v1",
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

            # Unsupported provider kind never fakes success.
            tts_provider = (
                await client.post(
                    "/api/v1/providers",
                    headers=headers,
                    json={
                        "kind": "tts",
                        "provider_key": "tts-pending",
                        "adapter_type": "unimplemented",
                        "endpoint": "https://api.openai.com/v1",
                    },
                )
            ).json()
            test_tts = await client.post(
                f"/api/v1/providers/{tts_provider['id']}/test", headers=headers
            )
            assert test_tts.status_code == 200
            assert test_tts.json()["status"] == "unsupported"
            assert test_tts.json()["error_code"] == "adapter_not_implemented"

    asyncio.run(run())


def test_operator_slot_inspection_release_and_usage_ledger_api(tmp_path: Path) -> None:
    from datetime import UTC, datetime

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
                        "kind": "llm",
                        "provider_key": "slot-check",
                        "adapter_type": "openai_compatible",
                        "endpoint": "https://llm.example.test/v1",
                        "api_key": "sk-slot-key",
                    },
                )
            ).json()
            pid = UUID(created["id"])

            # Simulate a gateway timeout leaving the durable slot in unknown state.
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

            # Inspect slot via API.
            slot_resp = await client.get(
                f"/api/v1/providers/{pid}/slot", headers=headers
            )
            assert slot_resp.status_code == 200
            slot_data = slot_resp.json()
            assert slot_data["lifecycle_state"] == "unknown"
            assert slot_data["request_id"] == str(req.request_id)
            assert slot_data["owner_epoch"] == 1

            # Wrong epoch rejected.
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

            # Valid operator release succeeds and advances epoch.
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

            # Record usage and verify /api/v1/providers/usage returns summary without secrets.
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
