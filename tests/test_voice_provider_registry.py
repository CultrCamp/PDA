import asyncio
import secrets
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI

from pda_api import voice_providers
from pda_api.provider_service import ProviderAPISettings
from pda_api.speech_usage import SpeechUsageRecord
from pda_api.voice_providers import (
    invalidate_speech_providers,
    resolve_speech_provider,
    resolve_speech_target,
    speech_capabilities,
)
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCapabilityView,
    ProviderCreateRecord,
    ProviderSpeechOptions,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher
from pda_providers.speech import SpeechProviderError, SpeechRequest, TTSProvider
from pda_providers.typecast_speech import TypeCastTTSProvider


def test_missing_configuration_is_unavailable():
    asyncio.run(_missing())


def test_character_voice_uses_its_source_and_replaces_an_older_cached_selection():
    asyncio.run(_character_voice())


async def _character_voice():
    import json

    from pda_api.speech_output import synthesize_sentence
    from pda_api.voice_providers import speech_preferences
    from pda_persistence.characters import CharacterBundle

    owner = uuid4()
    app = FastAPI()
    store = _store()
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    requests = []

    def respond(request):
        requests.append(request)
        return httpx2.Response(
            200, content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"}
        )

    app.state.providers_transport = httpx2.MockTransport(respond)
    await _add(store, owner, "old", "tts", "tts-1")
    old = await resolve_speech_provider(app, owner, "tts")
    source = await _add(store, owner, "shared", "tts", "tts-1")
    character_id = uuid4()
    character = CharacterBundle(
        id=character_id,
        name="Character",
        version=1,
        persona_id=uuid4(),
        live2d={
            "character_id": character_id,
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        personality={"character_id": character_id, "tone": "kind"},
        voice={
            "character_id": character_id,
            "provider_id": source.id,
            "voice": "nova",
            "style": "warm",
        },
    )

    class CharacterStorage:
        async def active(self, owner_id):
            assert owner_id == owner
            return character

    app.state.characters = CharacterStorage()
    preferences = await speech_preferences(app, owner)
    assert preferences["voice"] == "nova"
    assert preferences["style"] == "warm"
    assert (await speech_capabilities(app, owner))["tts"]["voices"] == ["nova"]
    selected = await resolve_speech_provider(app, owner, "tts")
    assert selected is not old
    chunks, failures = [], []

    async def getter():
        return cast(TTSProvider, selected)

    async def emit_chunk(chunk, _sample_rate):
        chunks.append(chunk)

    async def emit_failure(code):
        failures.append(code)

    result = await synthesize_sentence(
        "Hello.",
        provider_getter=getter,
        voice=preferences["voice"],
        language=None,
        style=preferences["style"],
        emit_chunk=emit_chunk,
        emit_failure=emit_failure,
    )
    assert result == "ok" and chunks and not failures
    assert requests[-1].url.path == "/shared/audio/speech"
    assert json.loads(requests[-1].content)["voice"] == "nova"
    assert json.loads(requests[-1].content)["instructions"] == "warm"
    character.voice.voice = None
    character.voice.style = None
    assert (await speech_preferences(app, owner))["voice"] is None
    assert (await speech_preferences(app, owner))["style"] is None
    assert (await speech_capabilities(app, owner))["tts"]["voices"] == []


async def _missing():
    app = FastAPI()
    owner = uuid4()
    assert (await speech_capabilities(app, owner))["stt"]["available"] is False
    with pytest.raises(SpeechProviderError, match="not_configured"):
        await resolve_speech_provider(app, owner, "stt")


def _store() -> InMemoryProviderStore:
    return InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )


async def _add(
    store,
    owner,
    key,
    capability,
    model,
    *,
    enabled=True,
    policy=None,
    speech_options=None,
    adapter_type="openai_compatible",
):
    return await store.create_provider(
        owner,
        ProviderCreateRecord(
            provider_key=key,
            adapter_type=adapter_type,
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
            speech_options=speech_options or ProviderSpeechOptions(),
        ),
    )


def test_registry_selects_configured_speech_without_models_discovery():
    asyncio.run(_registry())


async def _registry():
    owner = uuid4()
    app = FastAPI()
    store = _store()
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    requests = []

    def respond(request):
        requests.append(request)
        return httpx2.Response(401, json={"error": {"message": "unauthorized"}})

    app.state.providers_transport = httpx2.MockTransport(respond)
    await _add(store, owner, "disabled", "stt", "bad", enabled=False)
    await _add(store, owner, "transcribe", "stt", "whisper-1")
    await _add(store, owner, "speak", "tts", "custom-tts")
    caps = await speech_capabilities(app, owner)
    assert not requests
    assert caps["tts"]["available"] is True
    assert caps["tts"]["supports_style"] is True
    assert caps["tts"]["voices"] == []
    assert caps["stt"]["available"] is True
    stt = await resolve_speech_provider(app, owner, "stt")
    tts = await resolve_speech_provider(app, owner, "tts")
    assert not requests
    assert "secret-test" not in repr(stt) + repr(tts)
    assert await resolve_speech_provider(app, owner, "tts") is tts
    invalidate_speech_providers(app)
    assert await resolve_speech_provider(app, owner, "tts") is not tts
    assert not requests
    tts_provider = cast(TTSProvider, tts)
    with pytest.raises(SpeechProviderError, match="authentication"):
        [
            chunk
            async for chunk in tts_provider.synthesize(SpeechRequest(uuid4(), "hello"))
        ]
    assert requests[-1].url.path == "/speak/audio/speech"
    assert all(request.url.path != "/speak/models" for request in requests)
    other = uuid4()
    with pytest.raises(SpeechProviderError, match="not_configured"):
        await resolve_speech_provider(app, other, "stt")
    quota_provider = await _add(
        store,
        other,
        "quota",
        "tts",
        "tts-1",
        policy=UsagePolicyConfig(mode="hard", threshold=1),
    )
    count = len(requests)
    # A hard policy is enforced against the usage window, not unconditionally.
    assert await resolve_speech_provider(app, other, "tts") is not None
    assert (await speech_capabilities(app, other))["tts"]["available"] is True
    assert len(requests) == count
    await store.record_usage(
        other,
        SpeechUsageRecord(
            provider_id=quota_provider.id,
            provider_key="quota",
            request_id=uuid4(),
            model="tts-1",
            outcome="succeeded",
            error_code=None,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            measured=True,
            latency_ms=10,
            ttft_ms=5,
            estimated_cost=None,
            currency="USD",
            soft_limit_warning=False,
            occurred_at=datetime.now(UTC),
            pricing_version=1,
            unit="audio_seconds",
            audio_seconds=1.0,
        ),
    )
    invalidate_speech_providers(app)
    with pytest.raises(SpeechProviderError, match="quota_unavailable"):
        await resolve_speech_provider(app, other, "tts")
    assert len(requests) == count
    assert (await speech_capabilities(app, other))["tts"]["available"] is False


def test_speech_soft_policy_warns_but_stays_available():
    asyncio.run(_soft_policy())


async def _soft_policy():
    owner = uuid4()
    app = FastAPI()
    store = _store()
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    app.state.providers_transport = httpx2.MockTransport(lambda _: httpx2.Response(500))
    provider = await _add(
        store,
        owner,
        "soft",
        "tts",
        "tts-1",
        policy=UsagePolicyConfig(
            mode="soft",
            metric="audio_seconds",
            window="day",
            threshold=1.0,
            currency="EUR",
            version=4,
        ),
    )
    target = await resolve_speech_target(app, owner, "tts")
    assert target.soft_limit_warning is False
    assert target.pricing_version == 4
    assert target.currency == "EUR"
    await store.record_usage(
        owner,
        SpeechUsageRecord(
            provider_id=provider.id,
            provider_key="soft",
            request_id=uuid4(),
            model="tts-1",
            outcome="succeeded",
            error_code=None,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            measured=True,
            latency_ms=10,
            ttft_ms=5,
            estimated_cost=None,
            currency="EUR",
            soft_limit_warning=False,
            occurred_at=datetime.now(UTC),
            pricing_version=4,
            unit="audio_seconds",
            audio_seconds=1.5,
        ),
    )
    invalidate_speech_providers(app)
    warned = await resolve_speech_target(app, owner, "tts")
    assert warned.soft_limit_warning is True
    assert warned.pricing_version == 4
    assert (await speech_capabilities(app, owner))["tts"]["available"] is True


def test_speech_resolution_keeps_source_queue_across_cache_invalidation():
    async def run():
        owner = uuid4()
        app = FastAPI()
        store = _store()
        app.state.providers_store = store
        app.state.providers_settings = ProviderAPISettings()
        first_started = asyncio.Event()
        finish = asyncio.Event()
        calls = []

        async def respond(request):
            calls.append(request.headers["X-Client-Request-Id"])
            first_started.set()
            await finish.wait()
            return httpx2.Response(200, content=b"\x01\x02")

        app.state.providers_transport = httpx2.MockTransport(respond)
        await _add(store, owner, "speak", "tts", "custom-tts")

        async def synthesize(provider, request):
            return [chunk async for chunk in provider.synthesize(request)]

        older = cast(TTSProvider, await resolve_speech_provider(app, owner, "tts"))
        first = SpeechRequest(uuid4(), "first")
        first_task = asyncio.create_task(synthesize(older, first))
        await asyncio.wait_for(first_started.wait(), timeout=1)

        invalidate_speech_providers(app)
        newer = cast(TTSProvider, await resolve_speech_provider(app, owner, "tts"))
        assert newer is not older
        second = SpeechRequest(uuid4(), "second")
        second_task = asyncio.create_task(synthesize(newer, second))
        await asyncio.sleep(0)
        assert calls == [str(first.request_id)]

        finish.set()
        await asyncio.wait_for(asyncio.gather(first_task, second_task), timeout=1)
        assert calls == [str(first.request_id), str(second.request_id)]

    asyncio.run(run())


def test_typecast_tts_provider_uses_cached_voices_without_network():
    asyncio.run(_typecast_resolution())


async def _typecast_resolution():
    owner = uuid4()
    app = FastAPI()
    store = _store()
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    requests = []

    def respond(request):
        requests.append(request)
        return httpx2.Response(503, json={"error": {"message": "unexpected"}})

    app.state.providers_transport = httpx2.MockTransport(respond)
    created = await _add(
        store,
        owner,
        "typecast",
        "tts",
        "ssfm-v31",
        adapter_type="typecast",
    )
    await store.update_capability(
        owner,
        created.id,
        ProviderCapabilityView(voices=["voice-b", "voice-a"]),
    )
    caps = await speech_capabilities(app, owner)
    assert not requests
    assert caps["tts"]["available"] is True
    assert caps["tts"]["voices"] == ["voice-b", "voice-a"]
    provider = await resolve_speech_provider(app, owner, "tts")
    assert isinstance(provider, TypeCastTTSProvider)
    assert not requests
    provider_caps = await provider.capabilities()
    assert provider_caps.sample_rate == 32000
    assert provider_caps.audio_format == "pcm_s16le"
    assert provider_caps.supports_language is True
    assert provider_caps.supports_style is True
    assert provider_caps.supports_timing is False
    assert provider_caps.voices == ("voice-b", "voice-a")


def test_typecast_stt_is_not_configured():
    asyncio.run(_typecast_stt())


async def _typecast_stt():
    owner = uuid4()
    app = FastAPI()
    store = _store()
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    app.state.providers_transport = httpx2.MockTransport(lambda _: httpx2.Response(500))
    await _add(
        store,
        owner,
        "typecast-stt",
        "stt",
        "ssfm-v31",
        adapter_type="typecast",
    )
    with pytest.raises(SpeechProviderError, match="not_configured"):
        await resolve_speech_provider(app, owner, "stt")
    caps = await speech_capabilities(app, owner)
    assert caps["stt"]["available"] is False


def test_typecast_synthesis_does_not_call_voices_endpoint():
    asyncio.run(_typecast_synthesis())


async def _typecast_synthesis():
    import struct

    pcm = b"\x01\x02\x03\x04"
    fmt = struct.pack("<HHIIHH", 1, 1, 32000, 64000, 2, 16)
    body = (
        b"WAVE"
        + b"fmt "
        + struct.pack("<I", len(fmt))
        + fmt
        + b"data"
        + struct.pack("<I", len(pcm))
        + pcm
    )
    wav = b"RIFF" + struct.pack("<I", len(body)) + body
    owner = uuid4()
    app = FastAPI()
    store = _store()
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    paths = []

    def respond(request):
        paths.append(request.url.path)
        return httpx2.Response(200, content=wav, headers={"content-type": "audio/wav"})

    app.state.providers_transport = httpx2.MockTransport(respond)
    created = await _add(
        store,
        owner,
        "typecast-tts",
        "tts",
        "ssfm-v31",
        adapter_type="typecast",
    )
    await store.update_capability(
        owner,
        created.id,
        ProviderCapabilityView(voices=["voice-1"]),
    )
    provider = cast(TTSProvider, await resolve_speech_provider(app, owner, "tts"))
    chunks = [
        chunk
        async for chunk in provider.synthesize(
            SpeechRequest(uuid4(), "hello", voice="voice-1")
        )
    ]
    assert chunks == [pcm]
    assert paths == ["/typecast-tts/v1/text-to-speech/stream"]
    assert not any(path.endswith("/v3/voices") for path in paths)


def test_typecast_speech_resolution_keeps_source_queue_across_cache_invalidation():
    async def run():
        import struct

        pcm = b"\x01\x02\x03\x04"
        fmt = struct.pack("<HHIIHH", 1, 1, 32000, 64000, 2, 16)
        body = (
            b"WAVE"
            + b"fmt "
            + struct.pack("<I", len(fmt))
            + fmt
            + b"data"
            + struct.pack("<I", len(pcm))
            + pcm
        )
        wav = b"RIFF" + struct.pack("<I", len(body)) + body
        owner = uuid4()
        app = FastAPI()
        store = _store()
        app.state.providers_store = store
        app.state.providers_settings = ProviderAPISettings()
        first_started = asyncio.Event()
        finish = asyncio.Event()
        calls = []

        async def respond(request):
            calls.append(request.url.path)
            first_started.set()
            await finish.wait()
            return httpx2.Response(
                200, content=wav, headers={"content-type": "audio/wav"}
            )

        app.state.providers_transport = httpx2.MockTransport(respond)
        created = await _add(
            store,
            owner,
            "typecast-queue",
            "tts",
            "ssfm-v31",
            adapter_type="typecast",
        )
        await store.update_capability(
            owner,
            created.id,
            ProviderCapabilityView(voices=["voice-1"]),
        )

        async def synthesize(provider, request):
            return [chunk async for chunk in provider.synthesize(request)]

        older = cast(TTSProvider, await resolve_speech_provider(app, owner, "tts"))
        first_task = asyncio.create_task(
            synthesize(
                older,
                SpeechRequest(uuid4(), "first", voice="voice-1"),
            )
        )
        await asyncio.wait_for(first_started.wait(), timeout=1)

        invalidate_speech_providers(app)
        newer = cast(TTSProvider, await resolve_speech_provider(app, owner, "tts"))
        assert newer is not older
        second_task = asyncio.create_task(
            synthesize(
                newer,
                SpeechRequest(uuid4(), "second", voice="voice-1"),
            )
        )
        await asyncio.sleep(0)
        assert calls == ["/typecast-queue/v1/text-to-speech/stream"]

        finish.set()
        await asyncio.wait_for(asyncio.gather(first_task, second_task), timeout=1)
        assert calls == [
            "/typecast-queue/v1/text-to-speech/stream",
            "/typecast-queue/v1/text-to-speech/stream",
        ]

    asyncio.run(run())


def test_speech_provider_cache_respects_ttl(monkeypatch):
    asyncio.run(_cache_ttl(monkeypatch))


async def _cache_ttl(monkeypatch):
    owner = uuid4()
    app = FastAPI()
    store = _store()
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    requests = []

    def respond(request):
        requests.append(request)
        return httpx2.Response(200, json={"data": [{"id": "whisper-1"}]})

    app.state.providers_transport = httpx2.MockTransport(respond)
    await _add(store, owner, "cache-stt", "stt", "whisper-1")
    now = [100.0]
    monkeypatch.setattr(voice_providers, "monotonic", lambda: now[0])

    first = await resolve_speech_provider(app, owner, "stt")
    assert await resolve_speech_provider(app, owner, "stt") is first
    now[0] += 59.9
    assert await resolve_speech_provider(app, owner, "stt") is first
    now[0] += 0.2
    second = await resolve_speech_provider(app, owner, "stt")
    assert second is not first
    assert not requests


def test_provider_api_changes_invalidate_speech_provider_cache():
    asyncio.run(_provider_api_invalidation())


async def _provider_api_invalidation():
    from pda_api.main import create_app
    from pda_api.providers import install_providers

    owner = uuid4()
    origin = "https://voice.example.test"

    async def authorize(request) -> UUID:
        if request.headers.get("x-test-auth") != "owner":
            from starlette.exceptions import HTTPException

            raise HTTPException(401)
        return owner

    app = create_app(authorize=authorize, origin=origin)
    store = _store()
    requests = []

    def respond(request):
        requests.append(request)
        return httpx2.Response(200, json={"data": [{"id": "tts-1"}]})

    install_providers(
        app,
        authorize=authorize,
        origin=origin,
        store=store,
        settings=ProviderAPISettings(),
        transport=httpx2.MockTransport(respond),
    )
    headers = {"x-test-auth": "owner", "origin": origin}
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=origin
    ) as client:
        created = await client.post(
            "/api/v1/providers",
            headers=headers,
            json={
                "provider_key": "voice-tts",
                "endpoint": "http://localhost/voice",
                "capabilities": ["tts"],
                "capability_models": {"tts": "tts-1"},
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["speech_options"] == {"schema_version": 1, "stt": None}
        provider_id = created.json()["id"]

        first = await resolve_speech_provider(app, owner, "tts")
        assert await resolve_speech_provider(app, owner, "tts") is first
        assert not requests

        updated = await client.patch(
            f"/api/v1/providers/{provider_id}",
            headers=headers,
            json={"speech_options": {"stt": {"language": "en"}}},
        )
        assert updated.status_code == 200, updated.text
        second = await resolve_speech_provider(app, owner, "tts")
        assert second is not first
        assert not requests

        deleted = await client.delete(
            f"/api/v1/providers/{provider_id}", headers=headers
        )
        assert deleted.status_code == 204
        with pytest.raises(SpeechProviderError, match="not_configured"):
            await resolve_speech_provider(app, owner, "tts")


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
    target = await resolve_speech_target(app, owner, "tts")
    assert target.provider is app.state.voice_tts
    assert target.adapter_type == "injected"
    assert target.model == ""
    assert target.voice is None
    assert target.character is None
    caps = await speech_capabilities(app, owner)
    assert caps["stt"] == {"available": True, "supports_language": True}
    assert caps["tts"]["voices"] == ["preview"]


def test_speech_target_cache_separates_active_and_explicit_characters():
    asyncio.run(_target_cache_separation())


async def _target_cache_separation():
    from pda_persistence.characters import CharacterBundle

    owner = uuid4()
    app = FastAPI()
    store = _store()
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    app.state.providers_transport = httpx2.MockTransport(
        lambda _request: httpx2.Response(
            200, content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"}
        )
    )
    active_source = await _add(store, owner, "active-tts", "tts", "tts-1")
    explicit_source = await _add(store, owner, "explicit-tts", "tts", "tts-2")
    active_id = uuid4()
    explicit_id = uuid4()
    active_character = CharacterBundle(
        id=active_id,
        name="Active",
        version=1,
        persona_id=uuid4(),
        live2d={
            "character_id": active_id,
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        personality={"character_id": active_id, "tone": "kind"},
        voice={
            "character_id": active_id,
            "provider_id": active_source.id,
            "voice": "voice-a",
            "style": None,
        },
    )
    explicit_character = CharacterBundle(
        id=explicit_id,
        name="Explicit",
        version=2,
        persona_id=uuid4(),
        live2d={
            "character_id": explicit_id,
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        personality={"character_id": explicit_id, "tone": "kind"},
        voice={
            "character_id": explicit_id,
            "provider_id": explicit_source.id,
            "voice": "voice-b",
            "style": None,
        },
    )

    class CharacterStorage:
        async def active(self, owner_id):
            assert owner_id == owner
            return active_character

    app.state.characters = CharacterStorage()

    active_target = await resolve_speech_target(app, owner, "tts")
    explicit_target = await resolve_speech_target(
        app, owner, "tts", character=explicit_character
    )
    assert active_target.adapter_type == "openai_compatible"
    assert active_target.model == "tts-1"
    assert active_target.voice == "voice-a"
    assert active_target.character is active_character
    assert explicit_target.adapter_type == "openai_compatible"
    assert explicit_target.model == "tts-2"
    assert explicit_target.voice == "voice-b"
    assert explicit_target.character is explicit_character
    assert active_target.provider is not explicit_target.provider
    assert await resolve_speech_target(app, owner, "tts") is active_target
    assert (
        await resolve_speech_target(app, owner, "tts", character=explicit_character)
        is explicit_target
    )
    assert await resolve_speech_provider(app, owner, "tts") is active_target.provider
    assert (
        await resolve_speech_provider(app, owner, "tts", character=explicit_character)
        is explicit_target.provider
    )
    cache = app.state._speech_provider_cache
    assert (owner, "tts", active_id) in cache
    assert (owner, "tts", explicit_id) in cache
