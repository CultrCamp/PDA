import asyncio
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest

from pda_api.voice_providers import (
    resolve_speech_provider,
    speech_capabilities,
)
from pda_providers.typecast_speech import USER_AGENT
from test_providers_api import ORIGIN, _make_app

HEADERS = {"x-test-auth": "owner", "origin": ORIGIN}


async def _register_typecast(client, key: str = "typecast-tts"):
    response = await client.post(
        "/api/v1/providers",
        headers=HEADERS,
        json={
            "provider_key": key,
            "adapter_type": "typecast",
            "endpoint": "https://api.typecast.ai",
            "capabilities": ["tts"],
            "capability_models": {"tts": "ssfm-v31"},
            "api_key": "tc-secret-key",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_typecast_test_persists_voices_and_invalidates_cache(tmp_path: Path):
    async def run():
        owner = uuid4()
        seen = []

        def upstream(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return httpx2.Response(
                200,
                json={
                    "voices": [
                        {"voice_id": "voice-b", "voice_name": "Bravo"},
                        {"voice_id": "voice-a"},
                        {"voice_id": "voice-a"},
                    ]
                },
            )

        app, store, _ = _make_app(
            tmp_path, owner_id=owner, transport=httpx2.MockTransport(upstream)
        )
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await _register_typecast(client)
            provider_id = created["id"]

            first = await resolve_speech_provider(app, owner, "tts")
            first_caps = await first.capabilities()
            assert first_caps.voices == ()
            before = await speech_capabilities(app, owner)
            assert before["tts"]["voices"] == []
            assert not seen

            tested = await client.post(
                f"/api/v1/providers/{provider_id}/test", headers=HEADERS
            )
            assert tested.status_code == 200, tested.text
            result = tested.json()
            assert result["status"] == "ok"
            assert result["models"] == []
            assert result["voices"] == ["voice-a", "voice-b"]
            assert result["supports_streaming"] is True
            assert result["supports_remote_cancel"] is False
            assert result["supports_usage_reporting"] is False
            assert "tc-secret-key" not in tested.text
            assert len(seen) == 1
            assert seen[0].method == "GET"
            assert str(seen[0].url) == "https://api.typecast.ai/v3/voices"
            assert seen[0].headers["X-API-KEY"] == "tc-secret-key"
            assert seen[0].headers["User-Agent"] == USER_AGENT

            listed = await client.get("/api/v1/providers", headers=HEADERS)
            item = next(
                entry for entry in listed.json()["items"] if entry["id"] == provider_id
            )
            assert item["capability"]["voices"] == ["voice-a", "voice-b"]

            second = await resolve_speech_provider(app, owner, "tts")
            assert second is not first
            second_caps = await second.capabilities()
            assert second_caps.sample_rate == 32000
            assert second_caps.voices == ("voice-a", "voice-b")
            after = await speech_capabilities(app, owner)
            assert after["tts"]["voices"] == ["voice-a", "voice-b"]

            audits = await store.list_audit(owner)
            test_audit = next(a for a in audits if a.action == "provider.tested")
            assert test_audit.metadata["voices_count"] == 2
            assert test_audit.metadata["adapter_type"] == "typecast"

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status_code", "error_code"),
    [
        (401, "auth_failed"),
        (402, "provider_error"),
        (429, "rate_limited"),
        (500, "provider_error"),
    ],
)
def test_typecast_test_maps_provider_errors(
    tmp_path: Path, status_code: int, error_code: str
):
    async def run():
        owner = uuid4()

        def upstream(_: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(status_code, json={"error": {"message": "failed"}})

        app, _store, _ = _make_app(
            tmp_path, owner_id=owner, transport=httpx2.MockTransport(upstream)
        )
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            created = await _register_typecast(client, key="typecast-fail")
            tested = await client.post(
                f"/api/v1/providers/{created['id']}/test", headers=HEADERS
            )
            assert tested.status_code == 200, tested.text
            result = tested.json()
            assert result["status"] == "error"
            assert result["error_code"] == error_code
            assert result["voices"] == []
            listed = await client.get("/api/v1/providers", headers=HEADERS)
            item = next(
                entry
                for entry in listed.json()["items"]
                if entry["id"] == created["id"]
            )
            assert item["capability"]["last_test_status"] == "error"
            assert item["capability"]["last_test_error_code"] == error_code

    asyncio.run(run())
