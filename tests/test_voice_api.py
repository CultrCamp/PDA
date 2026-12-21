"""Authenticated transient voice seam; the real Main gateway stays in the path."""

import asyncio
import base64
import io
import secrets
import threading
import time
import wave
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chat_fixture import MODEL, SmokeProvider
from local_chat_preview import PreviewChat
from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_persistence.auth import MemoryAuthStore
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCreateRecord,
    ProviderSpeechOptions,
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
    tmp_path, *, stt=None, tts=None, enforce=False, chat_type=PreviewChat, provider=None
):
    auth_store = MemoryAuthStore()
    auth_store.state.owner_id = uuid4()
    gateway = LLMGateway(
        provider or SmokeProvider(),
        slot_store=LLMSlotStore.initialize(
            tmp_path / "slot", subscription_id=auth_store.state.owner_id
        ),
        timeout_seconds=4,
    )
    chat = chat_type(MainAgent(gateway, MODEL), owner_id=auth_store.state.owner_id)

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
    if enforce:
        auth_store.state.pending_owner_id = auth_store.state.owner_id
        auth_store.state.owner_id = None
    service = install_auth(
        app,
        AuthSettings(origin=ORIGIN, mode="enforce" if enforce else "disabled"),
        auth_store,
    )
    if enforce:
        asyncio.run(service.bootstrap(SETUP_TOKEN, 4102444800))
    app.state.chat = chat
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


def record(socket, generation):
    socket.send_json(
        frame(
            "voice.start",
            generation,
            0,
            sample_rate=24000,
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
        auth.state.owner_id = None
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
        async def submit(self, owner_id, key, text, trace_id):
            receipt = await super().submit(owner_id, key, text, trace_id)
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


def test_saved_provider_speech_options_drive_recognition_and_playback(tmp_path):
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
    asyncio.run(
        store.create_provider(
            auth.state.owner_id,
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
                speech_options=ProviderSpeechOptions(voice="echo", language="en"),
            ),
        )
    )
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
