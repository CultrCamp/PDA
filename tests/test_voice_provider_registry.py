import asyncio
from uuid import uuid4

import pytest
from fastapi import FastAPI

from pda_api.voice_providers import resolve_speech_provider, speech_capabilities
from pda_providers.speech import SpeechProviderError


def test_missing_configuration_is_unavailable():
    asyncio.run(_missing())


async def _missing():
    app = FastAPI()
    owner = uuid4()
    assert (await speech_capabilities(app, owner))["stt"]["available"] is False
    with pytest.raises(SpeechProviderError, match="not_configured"):
        await resolve_speech_provider(app, owner, "stt")


import secrets

import httpx2

from pda_api.provider_service import ProviderAPISettings
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCreateRecord,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher


def test_registry_selection_discovery_and_fail_closed():
    asyncio.run(_registry())


async def _registry():
    owner = uuid4()
    app = FastAPI()
    store = InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings(
        allowed_local_hosts=("localhost",)
    )
    requests = []
    status = 200
    models = ["whisper-1", "gpt-4o-mini-tts"]

    def respond(request):
        requests.append(request)
        assert request.headers["authorization"] == "Bearer secret-test"
        return httpx2.Response(status, json={"data": [{"id": m} for m in models]})

    app.state.providers_transport = httpx2.MockTransport(respond)

    async def add(key, capability, model, *, enabled=True, policy=None):
        return await store.create_provider(
            owner,
            ProviderCreateRecord(
                provider_key=key,
                adapter_type="openai_compatible",
                endpoint=f"http://localhost/{key}",
                capabilities=[capability],
                capability_models={capability: model},
                api_key="secret-test",
                key_scope_hash=None,
                timeout_seconds=3,
                is_default=False,
                enabled=enabled,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=policy or UsagePolicyConfig(),
            ),
        )

    await add("disabled", "stt", "bad", enabled=False)
    await add("transcribe", "stt", "whisper-1")
    await add("speak", "tts", "gpt-4o-mini-tts")
    caps = await speech_capabilities(app, owner)
    assert not requests
    assert caps["tts"]["supports_style"] is True
    assert "alloy" in caps["tts"]["voices"]
    stt = await resolve_speech_provider(app, owner, "stt")
    tts = await resolve_speech_provider(app, owner, "tts")
    assert requests[0].url.path == "/transcribe/models"
    assert requests[1].url.path == "/speak/models"
    assert "secret-test" not in repr(stt) + repr(tts)
    models.clear()
    with pytest.raises(SpeechProviderError, match="unsupported_model"):
        await resolve_speech_provider(app, owner, "tts")
    status = 401
    with pytest.raises(SpeechProviderError, match="authentication"):
        await resolve_speech_provider(app, owner, "tts")
    other = uuid4()
    with pytest.raises(SpeechProviderError, match="not_configured"):
        await resolve_speech_provider(app, other, "stt")
    await store.create_provider(
        other,
        ProviderCreateRecord(
            provider_key="quota",
            adapter_type="openai_compatible",
            endpoint="http://localhost/v1",
            capabilities=["tts"],
            capability_models={"tts": "tts-1"},
            api_key=None,
            key_scope_hash=None,
            timeout_seconds=3,
            is_default=False,
            enabled=True,
            allow_fallback=False,
            fallback_order=0,
            usage_policy=UsagePolicyConfig(mode="hard", threshold=1),
        ),
    )
    count = len(requests)
    with pytest.raises(SpeechProviderError, match="quota_unavailable"):
        await resolve_speech_provider(app, other, "tts")
    assert len(requests) == count
    assert (await speech_capabilities(app, other))["tts"]["available"] is False


def test_injected_provider_capabilities_and_resolution():
    asyncio.run(_injected())


async def _injected():
    from pda_providers.speech import SpeechCapabilities

    class Injected:
        async def capabilities(self):
            return SpeechCapabilities(voices=("preview",), supports_language=True)

    app = FastAPI()
    app.state.voice_stt = Injected()
    app.state.voice_tts = Injected()
    owner = uuid4()
    assert await resolve_speech_provider(app, owner, "stt") is app.state.voice_stt
    assert await resolve_speech_provider(app, owner, "tts") is app.state.voice_tts
    caps = await speech_capabilities(app, owner)
    assert caps["stt"] == {"available": True, "supports_language": True}
    assert caps["tts"]["voices"] == ["preview"]
