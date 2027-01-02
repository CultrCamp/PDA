"""Authenticated transient voice seam; the real Main gateway stays in the path."""

import asyncio
import base64
import io
import json
import secrets
import threading
import time
import wave
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chat_fixture import MODEL, SmokeProvider
from local_chat_preview import PreviewChat
from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.auth import AuthSettings, install_auth, utc_now
from pda_api.main import create_app
from pda_api.provider_service import ProviderAPISettings
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.characters import CharacterBundle
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCapability,
    ProviderCreateRecord,
    ProviderSpeechOptions,
    STTSpeechOptions,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCompleted,
    LLMEvent,
    LLMProviderError,
    LLMRequest,
    LLMTextDelta,
)
from pda_providers.mock_speech import MockSTTProvider, MockTTSProvider
from pda_providers.speech import SpeechCapabilities
from test_auth import ORIGIN, Authenticator, post, setup

SETUP_TOKEN = "synthetic-voice-test-setup-token-long-enough-123456"


class _UnconfirmedSlowProvider:
    """Streams slowly and never confirms remote cancellation."""

    def __init__(self) -> None:
        self._active: dict[UUID, bool] = {}

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        request_id = request.request_id
        self._active[request_id] = False
        try:
            if request.messages[-1].text == "긴 응답":
                for _ in range(20):
                    yield LLMTextDelta(request_id, "조각. ")
                    if self._active[request_id]:
                        raise LLMProviderError(
                            "Local stream closed; remote termination unconfirmed"
                        )
                    await asyncio.sleep(0.02)
            else:
                yield LLMTextDelta(request_id, "짧은 응답")
                if self._active[request_id]:
                    raise LLMProviderError(
                        "Local stream closed; remote termination unconfirmed"
                    )
        finally:
            self._active.pop(request_id, None)
        yield LLMCompleted(request_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        if request_id in self._active:
            self._active[request_id] = True
        return CancelResult.UNCONFIRMED


def fixture(
    tmp_path,
    *,
    stt=None,
    tts=None,
    enforce=False,
    chat_type=PreviewChat,
    provider=None,
    inject_speech=True,
):
    auth_store = MemoryNormalizedAuthStore()
    owner_id = uuid4()
    if enforce:
        auth_store.pending_owner_id = owner_id
    else:
        asyncio.run(auth_store.seed_owner(owner_id, now=utc_now()))
    gateway = LLMGateway(
        provider or SmokeProvider(),
        slot_store=LLMSlotStore.initialize(
            tmp_path / "slot", subscription_id=owner_id
        ),
        timeout_seconds=4,
    )
    chat = chat_type(MainAgent(gateway, MODEL), owner_id=owner_id)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(chat.run())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = create_app(origin=ORIGIN, lifespan=lifespan)
    service = install_auth(
        app,
        AuthSettings(origin=ORIGIN, mode="enforce" if enforce else "disabled"),
        auth_store,
    )
    if enforce:
        asyncio.run(service.bootstrap(SETUP_TOKEN, 4102444800))
    app.state.chat = chat
    if inject_speech:
        app.state.voice_stt = stt or MockSTTProvider(text="인식된 원문")
        app.state.voice_tts = tts or MockTTSProvider()
    return app, auth_store, chat


def frame(kind, generation, seq, **payload):
    return {
        "schema_version": 1,
        "type": kind,
        "generation_id": generation,
        "seq": seq,
        "payload": payload,
    }


def record(socket, generation, **start_payload):
    socket.send_json(
        frame(
            "voice.start",
            generation,
            0,
            sample_rate=24000,
            **start_payload,
        )
    )
    assert socket.receive_json()["type"] == "voice.ready"
    socket.send_json(
        frame(
            "voice.audio",
            generation,
            1,
            audio=base64.b64encode(b"\x01\x00" * 2400).decode(),
        )
    )
    socket.send_json(frame("voice.commit", generation, 2))


def speech_registry(tmp_path, handler):
    app, auth, _chat = fixture(tmp_path, inject_speech=False)
    store = InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    requests: list[httpx2.Request] = []

    def respond(request):
        requests.append(request)
        return handler(request)

    app.state.providers_transport = httpx2.MockTransport(respond)
    return app, auth, store, requests


def register_speech_provider(
    store: InMemoryProviderStore,
    owner: UUID,
    *,
    capabilities: list[ProviderCapability] | None = None,
    models: dict[ProviderCapability, str] | None = None,
    speech_options: ProviderSpeechOptions | None = None,
) -> UUID:
    return asyncio.run(
        store.create_provider(
            owner,
            ProviderCreateRecord(
                provider_key="registry-speech",
                adapter_type="openai_compatible",
                endpoint="https://speech.example.test/v1",
                capabilities=capabilities or ["stt", "tts"],
                capability_models=models or {"stt": "custom-stt", "tts": "custom-tts"},
                api_key="secret-speech",
                key_scope_hash=None,
                timeout_seconds=5,
                is_default=False,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(),
                speech_options=speech_options or ProviderSpeechOptions(),
            ),
        )
    ).id


def attach_character(
    app,
    owner: UUID,
    provider_id: UUID | None,
    *,
    voice: str | None = None,
    style: str | None = None,
) -> None:
    character_id = uuid4()
    character = CharacterBundle(
        id=character_id,
        name="Synthetic",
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
            "provider_id": provider_id,
            "voice": voice,
            "style": style,
        },
    )

    class CharacterStorage:
        async def active(self, owner_id):
            assert owner_id == owner
            return character

    app.state.characters = CharacterStorage()


def collect_voice_events(socket):
    events = []
    while not events or events[-1]["type"] != "speech.completed":
        events.append(socket.receive_json())
    return events


def speech_handler(*, speech_response):
    def handler(request):
        path = request.url.path
        if path.endswith("/models"):
            return httpx2.Response(404, json={"error": {"message": "no model list"}})
        if path.endswith("/audio/transcriptions"):
            return httpx2.Response(200, json={"text": "레지스트리 발화"})
        if path.endswith("/audio/speech"):
            return speech_response(request)
        return httpx2.Response(404, json={"error": {"message": "not found"}})

    return handler


def pcm_audio_response(request):
    del request
    return httpx2.Response(
        200,
        content=b"\x01\x00" * 600,
        headers={"content-type": "audio/pcm"},
    )


def test_registry_tts_not_configured_reports_tts_failure_and_text_fallback(tmp_path):
    app, auth, store, requests = speech_registry(
        tmp_path, speech_handler(speech_response=pcm_audio_response)
    )
    register_speech_provider(
        store,
        auth.owner_id,
        capabilities=["stt"],
        models={"stt": "custom-stt"},
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        events = collect_voice_events(socket)
    failures = [e for e in events if e["type"] == "voice.failed"]
    assert failures
    assert failures[0]["payload"] == {"stage": "tts", "code": "not_configured"}
    assert not any(e["type"] == "speech.chunk" for e in events)
    assert events[-1]["payload"]["text_fallback"] is True
    assert all(not request.url.path.endswith("/models") for request in requests)


def test_registry_tts_ignores_models_listing_and_omits_unset_voice(tmp_path):
    app, auth, store, requests = speech_registry(
        tmp_path, speech_handler(speech_response=pcm_audio_response)
    )
    register_speech_provider(store, auth.owner_id)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        capabilities = client.get("/api/v1/voice/capabilities").json()
        assert capabilities["tts"]["available"] is True
        assert capabilities["tts"]["voices"] == []
        record(socket, str(uuid4()))
        events = collect_voice_events(socket)
    assert any(
        e["type"] == "voice.transcript" and e["payload"]["text"] == "레지스트리 발화"
        for e in events
    )
    assert any(e["type"] == "speech.chunk" for e in events)
    assert not any(e["type"] == "voice.failed" for e in events)
    assert events[-1]["payload"]["text_fallback"] is False
    speech_requests = [
        request for request in requests if request.url.path.endswith("/audio/speech")
    ]
    assert speech_requests
    payloads = [json.loads(request.content) for request in speech_requests]
    assert all(payload["model"] == "custom-tts" for payload in payloads)
    assert all("voice" not in payload for payload in payloads)
    assert all(not request.url.path.endswith("/models") for request in requests)


def test_registry_tts_uses_configured_character_voice_binding(tmp_path):
    app, auth, store, requests = speech_registry(
        tmp_path, speech_handler(speech_response=pcm_audio_response)
    )
    provider_id = register_speech_provider(store, auth.owner_id)
    attach_character(
        app,
        auth.owner_id,
        provider_id,
        voice="custom-voice",
        style="warm",
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        capabilities = client.get("/api/v1/voice/capabilities").json()
        assert capabilities["tts"]["voices"] == ["custom-voice"]
        record(socket, str(uuid4()))
        events = collect_voice_events(socket)
    assert any(e["type"] == "speech.chunk" for e in events)
    payloads = [
        json.loads(request.content)
        for request in requests
        if request.url.path.endswith("/audio/speech")
    ]
    assert payloads
    assert all(payload["voice"] == "custom-voice" for payload in payloads)
    assert all(payload["instructions"] == "warm" for payload in payloads)


def test_registry_speech_records_audio_usage_ledger(tmp_path):
    app, auth, store, requests = speech_registry(
        tmp_path, speech_handler(speech_response=pcm_audio_response)
    )
    provider_id = register_speech_provider(store, auth.owner_id)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        events = collect_voice_events(socket)
    assert any(e["type"] == "speech.chunk" for e in events)
    assert requests
    summary = asyncio.run(store.usage_summary(auth.owner_id))
    assert summary.total_requests >= 2
    assert summary.succeeded_count >= 2
    assert summary.measured_audio_seconds > 0
    assert summary.estimated_audio_seconds == 0.0
    assert summary.pricing_versions == [1]
    for entry in summary.recent:
        assert entry.provider_id == provider_id
        assert entry.provider_key == "registry-speech"
        assert entry.outcome == "succeeded"
        assert entry.unit == "audio_seconds"
        assert entry.audio_seconds is not None and entry.audio_seconds > 0
        assert entry.measured is True
        assert entry.pricing_version == 1
        assert entry.total_tokens == 0
    audio_window = asyncio.run(
        store.windowed_usage(
            auth.owner_id, provider_id, metric="audio_seconds", window="day"
        )
    )
    assert audio_window == pytest.approx(summary.measured_audio_seconds)


@pytest.mark.parametrize(
    ("status", "code"),
    [(400, "invalid_request"), (404, "unsupported_model")],
)
def test_registry_tts_http_error_codes_surface_as_voice_failed(tmp_path, status, code):
    def failed_response(request):
        del request
        return httpx2.Response(
            status, json={"error": {"message": "synthetic tts failure"}}
        )

    app, auth, store, _requests = speech_registry(
        tmp_path, speech_handler(speech_response=failed_response)
    )
    register_speech_provider(store, auth.owner_id)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        events = collect_voice_events(socket)
    failures = [
        e["payload"]
        for e in events
        if e["type"] == "voice.failed"
        and e["payload"]["stage"] == "tts"
        and e["payload"]["code"] == code
    ]
    assert failures
    assert not any(e["type"] == "speech.chunk" for e in events)
    assert events[-1]["payload"]["text_fallback"] is True


def test_registry_tts_rejects_non_pcm_audio_response(tmp_path):
    def mp3_response(request):
        del request
        return httpx2.Response(
            200,
            content=b"ID3synthetic-mp3",
            headers={"content-type": "audio/mpeg"},
        )

    app, auth, store, _requests = speech_registry(
        tmp_path, speech_handler(speech_response=mp3_response)
    )
    register_speech_provider(store, auth.owner_id)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        events = collect_voice_events(socket)
    failures = [
        e["payload"]
        for e in events
        if e["type"] == "voice.failed"
        and e["payload"]["stage"] == "tts"
        and e["payload"]["code"] == "unsupported_format"
    ]
    assert failures
    assert not any(e["type"] == "speech.chunk" for e in events)
    assert events[-1]["payload"]["text_fallback"] is True


def test_ptt_transcript_enters_main_automatically_and_speech_is_transient(tmp_path):
    app, _auth, _chat = fixture(tmp_path)
    generation = str(uuid4())
    with TestClient(app, base_url=ORIGIN) as client:
        with client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket:
            record(socket, generation)
            transcript = socket.receive_json()
            assert transcript["type"] == "voice.transcript"
            assert transcript["payload"]["text"] == "인식된 원문"
            assert (
                client.get("/api/v1/messages").json()["items"][0]["text"]
                == "인식된 원문"
            )
            events = []
            while True:
                event = socket.receive_json()
                events.append(event)
                if event["type"] == "speech.completed":
                    break
            assert events[0]["type"] == "voice.turn"
            audio = [e for e in events if e["type"] == "speech.chunk"]
            assert audio
            assert all(e["stream_id"] == generation for e in events)
            assert all(e["payload"]["sample_rate"] == 24000 for e in audio)
        messages = client.get("/api/v1/messages").json()["items"]
        assert messages[0]["text"] == "인식된 원문"
        assert messages[-1]["state"] == "succeeded"
        durable_events = client.get("/api/v1/events").json()["items"]
        assert all(e["type"].startswith("chat.") for e in durable_events)
        assert "audio" not in str(durable_events)


def test_binary_or_malformed_frames_fail_closed_without_reflecting_audio(tmp_path):
    app, _auth, _chat = fixture(tmp_path)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        socket.send_bytes(b"synthetic-private-audio")
        with pytest.raises(WebSocketDisconnect) as failure:
            socket.receive_json()
        assert failure.value.code == 1008


def test_voice_capabilities_are_authenticated_config_only_and_not_cached(tmp_path):
    app, _auth, _chat = fixture(tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        result = client.get("/api/v1/voice/capabilities")
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["tts"]["voices"] == ["alloy"]
        assert result.json()["tts"]["supports_timing"] is False


@pytest.mark.parametrize(
    "stt", [MockSTTProvider(text=""), MockSTTProvider(failure="timeout")]
)
def test_stt_failure_never_submits_a_turn_and_text_chat_remains_available(
    tmp_path, stt
):
    app, _auth, _chat = fixture(tmp_path, stt=stt)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        event = socket.receive_json()
        assert event["type"] == "voice.failed"
        assert event["payload"]["stage"] == "stt"
        assert client.get("/api/v1/messages").json()["items"] == []


@pytest.mark.parametrize("text", ["-", ".", "!!!", "   "])
def test_punctuation_only_stt_transcript_is_rejected_as_empty(tmp_path, text):
    app, _auth, _chat = fixture(tmp_path, stt=MockSTTProvider(text=text))
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        event = socket.receive_json()
        assert event["type"] == "voice.failed"
        assert event["payload"] == {"stage": "stt", "code": "empty_transcript"}
        assert client.get("/api/v1/messages").json()["items"] == []


def test_numeric_only_stt_transcript_is_still_submitted(tmp_path):
    app, _auth, _chat = fixture(tmp_path, stt=MockSTTProvider(text="123"))
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        transcript = socket.receive_json()
        assert transcript["type"] == "voice.transcript"
        assert transcript["payload"]["text"] == "123"
        assert client.get("/api/v1/messages").json()["items"][0]["text"] == "123"


def test_tts_failure_keeps_the_completed_main_text(tmp_path):
    app, _auth, _chat = fixture(tmp_path, tts=MockTTSProvider(failure="timeout"))
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        generation = str(uuid4())
        record(socket, generation)
        assert socket.receive_json()["type"] == "voice.transcript"
        events = []
        while not events or events[-1]["type"] != "speech.completed":
            events.append(socket.receive_json())
        assert any(
            e["type"] == "voice.failed" and e["payload"]["stage"] == "tts"
            for e in events
        )
        assert events[-1]["payload"]["text_fallback"] is True
        assert (
            client.get("/api/v1/messages").json()["items"][-1]["state"] == "succeeded"
        )


def test_continuous_silent_frames_are_accepted_and_keep_prior_audio(tmp_path):
    observed = []

    class CaptureSTT(MockSTTProvider):
        async def transcribe(self, source):
            observed.append(source.audio)
            return "발화"

    app, _auth, _chat = fixture(tmp_path, stt=CaptureSTT())
    generation = str(uuid4())
    spoken = b"\x01\x00" * 240
    silent = b"\x00\x00" * 240
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        socket.send_json(frame("voice.start", generation, 0, sample_rate=24000))
        assert socket.receive_json()["type"] == "voice.ready"
        socket.send_json(
            frame(
                "voice.audio",
                generation,
                1,
                audio=base64.b64encode(spoken).decode(),
            )
        )
        for seq in range(2, 5):
            socket.send_json(
                frame(
                    "voice.audio",
                    generation,
                    seq,
                    audio=base64.b64encode(silent).decode(),
                )
            )
        socket.send_json(frame("voice.commit", generation, 5))
        transcript = socket.receive_json()
        assert transcript["type"] == "voice.transcript"
        assert transcript["payload"]["text"] == "발화"
        assert client.get("/api/v1/messages").json()["items"][0]["text"] == "발화"
    assert observed
    with wave.open(io.BytesIO(observed[0]), "rb") as pcm:
        assert pcm.getnframes() == 240 * 4
        assert pcm.readframes(240) == spoken
        assert pcm.readframes(240 * 3) == silent * 3


def test_late_audio_after_commit_is_ignored_without_closing_the_socket(tmp_path):
    app, _auth, _chat = fixture(tmp_path)
    generation = str(uuid4())
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, generation)
        socket.send_json(
            frame(
                "voice.audio",
                generation,
                3,
                audio=base64.b64encode(b"\x02\x00" * 100).decode(),
            )
        )
        transcript = socket.receive_json()
        assert transcript["type"] == "voice.transcript"
        assert transcript["payload"]["text"] == "인식된 원문"
        events = []
        while not events or events[-1]["type"] != "speech.completed":
            events.append(socket.receive_json())
        socket.send_json(frame("voice.start", str(uuid4()), 0))
        assert socket.receive_json()["type"] == "voice.ready"
        messages = client.get("/api/v1/messages").json()["items"]
        assert len([m for m in messages if m["role"] == "user"]) == 1


def test_barge_in_invalidates_old_generation_and_cancels_main_without_replay(tmp_path):
    app, _auth, _chat = fixture(tmp_path, tts=MockTTSProvider(delay_seconds=0.1))
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        old, new = str(uuid4()), str(uuid4())
        record(socket, old)
        assert socket.receive_json()["type"] == "voice.transcript"
        turn = socket.receive_json()
        assert turn["type"] == "voice.turn"
        record(socket, new)
        # These are from the stopped capture and must not attach to the new one.
        socket.send_json(
            frame("voice.audio", old, 4, audio=base64.b64encode(b"\x01\x00").decode())
        )
        event = socket.receive_json()
        assert event["type"] == "voice.transcript" and event["stream_id"] == new
        messages = client.get("/api/v1/messages").json()["items"]
        assert len([m for m in messages if m["role"] == "user"]) == 2


@pytest.mark.parametrize("headers", [{}, {"origin": "https://foreign.example.test"}])
def test_voice_requires_an_exact_origin_even_with_explicit_disabled_auth(
    tmp_path, headers
):
    app, _auth, _chat = fixture(tmp_path)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        pytest.raises(WebSocketDisconnect) as result,
        client.websocket_connect("wss://testserver/api/v1/voice/ws", headers=headers),
    ):
        pass
    assert result.value.code == 1008


def test_idle_voice_revalidates_owner_and_fails_closed(tmp_path):
    app, auth, _chat = fixture(tmp_path)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        socket.send_json(frame("voice.start", str(uuid4()), 0))
        assert socket.receive_json()["type"] == "voice.ready"
        asyncio.run(auth.clear_owner())
        with pytest.raises(WebSocketDisconnect) as result:
            socket.receive_json()
        assert result.value.code == 1008


def test_unsupported_audio_format_falls_back_without_labeling_wrong_audio_as_pcm(
    tmp_path,
):
    class UnsupportedFormat(MockTTSProvider):
        async def capabilities(self):
            return SpeechCapabilities(
                voices=("alloy",), sample_rate=48000, audio_format="mp3"
            )

    app, _auth, _chat = fixture(tmp_path, tts=UnsupportedFormat())
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        generation = str(uuid4())
        record(socket, generation)
        assert socket.receive_json()["type"] == "voice.transcript"
        events = []
        while not events or events[-1]["type"] != "speech.completed":
            events.append(socket.receive_json())
        assert not any(e["type"] == "speech.chunk" for e in events)
        assert any(e["type"] == "voice.failed" for e in events)


def test_voice_enforced_session_revoke_stops_an_idle_recording(tmp_path):
    app, _auth, _chat = fixture(tmp_path, enforce=True)
    with TestClient(app, base_url=ORIGIN) as client:
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
            ),
        ):
            pass
        assert client.get("/api/v1/voice/capabilities").status_code == 401
        assert setup(client, SETUP_TOKEN, Authenticator()).status_code == 200
        with client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket:
            socket.send_json(frame("voice.start", str(uuid4()), 0))
            assert socket.receive_json()["type"] == "voice.ready"
            assert post(client, "revoke-all").status_code == 200
            with pytest.raises(WebSocketDisconnect) as result:
                socket.receive_json()
            assert result.value.code == 1008


def test_two_voice_clients_share_the_main_queue_and_reconnect_does_not_replay_audio(
    tmp_path,
):
    app, _auth, _chat = fixture(tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        with (
            client.websocket_connect(
                "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
            ) as first,
            client.websocket_connect(
                "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
            ) as second,
        ):
            one, two = str(uuid4()), str(uuid4())
            record(first, one)
            record(second, two)
            assert (
                first.receive_json()["type"]
                == second.receive_json()["type"]
                == "voice.transcript"
            )
            for socket in (first, second):
                while socket.receive_json()["type"] != "speech.completed":
                    pass
        active = 0
        for event in client.get("/api/v1/events").json()["items"]:
            if event["type"] == "chat.started":
                active += 1
                assert active == 1
            elif event["type"] in {"chat.completed", "chat.cancelled", "chat.failed"}:
                active -= 1
        assert active == 0
        with client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as reconnected:
            reconnected.send_json(frame("voice.start", str(uuid4()), 0))
            assert reconnected.receive_json()["type"] == "voice.ready"


def test_cancel_during_admission_waits_for_receipt_and_cancels_that_turn(tmp_path):
    committed = threading.Event()

    class DelayedSubmit(PreviewChat):
        async def submit(self, owner_id, key, text, trace_id, **kwargs):
            receipt = await super().submit(owner_id, key, text, trace_id, **kwargs)
            committed.set()
            await asyncio.sleep(0.2)
            return receipt

    app, _auth, _chat = fixture(
        tmp_path, stt=MockSTTProvider(text="/slow"), chat_type=DelayedSubmit
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        old = str(uuid4())
        record(socket, old)
        assert committed.wait(timeout=3)
        socket.send_json(frame("voice.cancel", old, 3))
        assert socket.receive_json()["type"] == "speech.stopped"
        socket.send_json(frame("voice.start", str(uuid4()), 0))
        assert socket.receive_json()["type"] == "voice.ready"
        for _ in range(15):
            messages = client.get("/api/v1/messages").json()["items"]
            if messages[0]["state"] == "cancelled":
                break
            time.sleep(0.2)
        assert messages[0]["state"] == "cancelled"
        assert len([message for message in messages if message["role"] == "user"]) == 1


def test_saved_provider_stt_language_and_character_voice_drive_recognition_and_playback(
    tmp_path,
):
    observed = []

    class Transcriber(MockSTTProvider):
        async def transcribe(self, source):
            observed.append(source.language)
            return "configured speech"

    class Speaker:
        async def capabilities(self):
            return SpeechCapabilities(voices=("echo",))

        async def synthesize(self, request):
            observed.append(request.voice)
            yield b"\x01\x00" * 100

    app, auth, _chat = fixture(tmp_path, stt=Transcriber(), tts=Speaker())
    store = InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )
    app.state.providers_store = store
    provider_id = asyncio.run(
        store.create_provider(
            auth.owner_id,
            ProviderCreateRecord(
                provider_key="speech",
                adapter_type="openai_compatible",
                endpoint="https://example.test/v1",
                capabilities=["stt", "tts"],
                capability_models={"stt": "configured-stt", "tts": "configured-tts"},
                api_key=None,
                key_scope_hash=None,
                timeout_seconds=5,
                is_default=False,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(),
                speech_options=ProviderSpeechOptions(
                    stt=STTSpeechOptions(language="en"),
                ),
            ),
        )
    ).id
    attach_character(app, auth.owner_id, provider_id, voice="echo")
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        while socket.receive_json()["type"] != "speech.completed":
            pass
    assert observed == ["en", "echo", "echo"]


def test_voice_cancel_mid_stream_releases_slot_for_followup_text(tmp_path):
    provider = _UnconfirmedSlowProvider()
    app, _auth, _chat = fixture(
        tmp_path, stt=MockSTTProvider(text="긴 응답"), provider=provider
    )
    with TestClient(app, base_url=ORIGIN) as client:
        with client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket:
            generation = str(uuid4())
            record(socket, generation)
            transcript = socket.receive_json()
            assert transcript["type"] == "voice.transcript"
            while True:
                event = socket.receive_json()
                if event["type"] == "speech.chunk":
                    break

            socket.send_json(frame("voice.cancel", generation, 3))
            while True:
                event = socket.receive_json()
                if event["type"] == "speech.stopped":
                    break

            user_state = "running"
            for _ in range(12):
                items = client.get("/api/v1/messages").json()["items"]
                users = [m for m in items if m["role"] == "user"]
                if users and users[0]["state"] in {"cancelled", "failed"}:
                    user_state = users[0]["state"]
                    break
                time.sleep(0.1)
            assert user_state == "cancelled"

        turn_response = client.post(
            "/api/v1/turns",
            json={"text": "다음 질문"},
            headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        )
        assert turn_response.status_code == 202
        for _ in range(10):
            items = client.get("/api/v1/messages").json()["items"]
            if any(
                message["role"] == "assistant" and message["text"] == "짧은 응답"
                for message in items
            ):
                break
            time.sleep(0.1)
        assert any(
            message["role"] == "assistant" and message["text"] == "짧은 응답"
            for message in items
        )


class _CountingTTS:
    def __init__(self) -> None:
        self.requests = []
        self.capabilities_calls = 0

    async def capabilities(self) -> SpeechCapabilities:
        self.capabilities_calls += 1
        return SpeechCapabilities(voices=("alloy",), supports_language=True)

    async def synthesize(self, request):
        self.requests.append(request)
        yield b"\x01\x00" * 100


def test_voice_sfw_mode_skips_tts_plan_and_normal_mode_restores_contract(
    tmp_path, monkeypatch
):
    from pda_api import speech_pipeline

    tts = _CountingTTS()
    resolved: list[str] = []
    snapshots: list[str] = []
    original_resolve = speech_pipeline.resolve_speech_target
    original_snapshot = speech_pipeline.snapshot_utterance

    async def tracking_resolve(*args, **kwargs):
        resolved.append(args[2])
        return await original_resolve(*args, **kwargs)

    async def tracking_snapshot(*args, **kwargs):
        snapshots.append("snapshot")
        return await original_snapshot(*args, **kwargs)

    monkeypatch.setattr(speech_pipeline, "resolve_speech_target", tracking_resolve)
    monkeypatch.setattr(speech_pipeline, "snapshot_utterance", tracking_snapshot)
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        sfw_generation = str(uuid4())
        record(socket, sfw_generation, mode="sfw")
        assert socket.receive_json()["type"] == "voice.transcript"
        events = collect_voice_events(socket)
        assert not any(
            event["type"] in {"voice.plan", "speech.chunk", "voice.failed"}
            for event in events
        )
        assert events[-1]["payload"] == {"text_fallback": False, "skipped": True}
        assert sum(1 for event in events if event["type"] == "speech.completed") == 1
        assert tts.requests == []
        assert tts.capabilities_calls == 0
        assert resolved == []
        assert snapshots == []

        normal_generation = str(uuid4())
        record(socket, normal_generation, mode="normal")
        assert socket.receive_json()["type"] == "voice.transcript"
        events = collect_voice_events(socket)
        types = [event["type"] for event in events]
        assert "voice.plan" in types
        assert "speech.chunk" in types
        assert types.index("voice.plan") < types.index("speech.chunk")
        assert events[-1]["payload"] == {"text_fallback": False}
        assert len(tts.requests) == 2
        assert tts.capabilities_calls == 1
        assert resolved == ["tts"]
        assert len(snapshots) == 1
    plan = next(event for event in events if event["type"] == "voice.plan")
    payload = plan["payload"]
    assert payload["generation_id"] == normal_generation
    assert payload["utterance_id"]
    assert payload["segment_id"] == "0:seg_1"
    assert payload["sentence_index"] == 0
    assert payload["binding"]["role"] == "primary"
    assert payload["plan"]["motion"] == "speaking"
    assert payload["loss_report"]["features"]["text"] == "applied"
    assert payload["timing_source"] == "estimated"
    assert payload["audio"]["sample_rate"] == 24000
    assert payload["audio"]["channels"] == 1
    chunk = next(event for event in events if event["type"] == "speech.chunk")
    assert chunk["payload"]["generation_id"] == normal_generation
    assert chunk["payload"]["utterance_id"] == payload["utterance_id"]
    assert chunk["payload"]["segment_id"] == "0:seg_1"
    assert chunk["payload"]["encoding"] == "pcm_s16le"
    assert chunk["payload"]["channels"] == 1


def test_voice_unknown_mode_normalizes_to_normal_and_plan_is_not_replayed(tmp_path):
    tts = _CountingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        generation = str(uuid4())
        record(socket, generation, mode="unsupported")
        assert socket.receive_json()["type"] == "voice.transcript"
        events = collect_voice_events(socket)
    assert any(event["type"] == "voice.plan" for event in events)
    assert any(event["type"] == "speech.chunk" for event in events)
    assert events[-1]["payload"] == {"text_fallback": False}
    durable = client.get("/api/v1/events?after=0").json()["items"]
    assert all(event["type"].startswith("chat.") for event in durable)
    assert "voice.plan" not in str(durable)
    assert "speech.chunk" not in str(durable)
    with client.websocket_connect(
        "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
    ) as reconnected:
        reconnected.send_json(frame("voice.start", str(uuid4()), 0))
        assert reconnected.receive_json()["type"] == "voice.ready"


def test_voice_plan_is_not_emitted_for_failed_tts(tmp_path):
    tts = _CountingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    app.state.voice_tts = MockTTSProvider(failure="timeout")
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        assert socket.receive_json()["type"] == "voice.transcript"
        events = collect_voice_events(socket)
    assert not any(event["type"] == "voice.plan" for event in events)
    assert not any(event["type"] == "speech.chunk" for event in events)
    assert any(
        event["type"] == "voice.failed"
        and event["payload"] == {"stage": "tts", "code": "timeout"}
        for event in events
    )
    assert events[-1]["payload"]["text_fallback"] is True


def test_voice_session_registry_stops_only_owner_sessions() -> None:
    from pda_api.voice import VoiceSessionRegistry

    class Session:
        def __init__(self, owner_id: UUID) -> None:
            self.owner_id = owner_id
            self.stops = 0

        async def stop(self) -> None:
            self.stops += 1

    registry = VoiceSessionRegistry()
    owner = uuid4()
    other = uuid4()
    first = Session(owner)
    second = Session(owner)
    foreign = Session(other)
    for item in (first, second, foreign):
        registry.register(item)
    asyncio.run(registry.stop_owner(owner, "character_switched"))
    assert first.stops == second.stops == 1
    assert foreign.stops == 0
    registry.unregister(first)
    registry.unregister(second)
    asyncio.run(registry.stop_owner(owner, "character_switched"))
    assert first.stops == 1


def test_voice_registry_stop_owner_stops_active_session_and_drops_late_frames() -> None:
    from types import SimpleNamespace
    from typing import Any, cast

    from pda_api.voice import VoiceSession, VoiceSessionRegistry

    owner = uuid4()

    class Socket:
        def __init__(self, app) -> None:
            self.app = app
            self.sent: list[dict[str, object]] = []

        async def send_json(self, data: dict[str, object]) -> None:
            self.sent.append(data)

    class Auth:
        async def authorize(self, request, *, revalidate=False):
            del request, revalidate
            return owner

    class Chat:
        async def cancel(self, owner_id, turn_id):
            raise AssertionError("idle stopped session must not cancel a turn")

    app = SimpleNamespace(
        state=SimpleNamespace(
            auth=Auth(),
            characters=None,
            providers_store=None,
            chat=Chat(),
        )
    )
    socket = Socket(app)
    session = VoiceSession(cast(Any, socket), owner)
    registry = VoiceSessionRegistry()
    registry.register(session)
    old_generation = uuid4()
    new_generation = uuid4()

    async def exercise() -> None:
        await session.handle(
            json.dumps(frame("voice.start", str(old_generation), 0, sample_rate=24000))
        )
        assert session.generation == old_generation
        await registry.stop_owner(owner, "character_switched")
        assert session.generation is None
        assert session.stage == "idle"
        # Late input frames for the stopped generation are ignored.
        await session.handle(
            json.dumps(
                frame(
                    "voice.audio",
                    str(old_generation),
                    1,
                    audio=base64.b64encode(b"\x01\x00" * 240).decode(),
                )
            )
        )
        await session.handle(json.dumps(frame("voice.commit", str(old_generation), 2)))
        assert session.turn_id is None
        # Late output frames from the previous generation are dropped.
        await session.emit(old_generation, "speech.chunk", audio="late")
        # The socket remains usable for a fresh generation after the stop.
        await session.handle(
            json.dumps(frame("voice.start", str(new_generation), 0, sample_rate=24000))
        )
        assert session.generation == new_generation

    asyncio.run(exercise())
    assert [event["type"] for event in socket.sent] == ["voice.ready", "voice.ready"]


def test_voice_events_include_active_character_generation_and_epoch(tmp_path) -> None:
    from datetime import UTC, datetime

    from pda_persistence.characters import ActiveCharacterMeta, ActiveCharacterState

    app, auth, store, _requests = speech_registry(
        tmp_path, speech_handler(speech_response=pcm_audio_response)
    )
    provider_id = register_speech_provider(store, auth.owner_id)
    attach_character(app, auth.owner_id, provider_id, voice="custom-voice")
    base = app.state.characters
    original = asyncio.run(base.active(auth.owner_id))
    generation = uuid4()
    state = ActiveCharacterState(
        character=original,
        active=ActiveCharacterMeta(
            character_id=original.id,
            bundle_version=original.version,
            generation_id=generation,
            epoch=3,
            version=2,
            updated_at=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
        ),
    )

    class ActiveStorage:
        async def active(self, owner_id):
            assert owner_id == auth.owner_id
            return original

        async def active_state(self, owner_id):
            assert owner_id == auth.owner_id
            return state

    app.state.characters = ActiveStorage()
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, str(uuid4()))
        events = collect_voice_events(socket)
    relevant = [
        event
        for event in events
        if event["type"]
        in {
            "voice.plan",
            "speech.chunk",
            "speech.completed",
            "speech.stopped",
            "voice.failed",
        }
    ]
    assert relevant
    assert all(
        event["payload"]["character_generation_id"] == str(generation)
        and event["payload"]["character_epoch"] == 3
        for event in relevant
    )
