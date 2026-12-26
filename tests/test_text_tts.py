"""Text-turn speech output: ephemeral stream delivery, toggle gating, and cancellation."""

import asyncio
import base64
import json
import logging
import threading
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from chat_fixture import MODEL
from pda_api.speech_output import MAX_AUDIO_BYTES
from pda_emotion import (
    EmotionDelta,
    EmotionEngine,
    EmotionProposal,
    ExpressionHint,
    InMemoryEmotionStore,
)
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMEvent,
    LLMRequest,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_providers.speech import SpeechCapabilities, SpeechProviderError, SpeechRequest
from test_auth import ORIGIN
from test_voice_api import _UnconfirmedSlowProvider, fixture, frame, record

TURN_HEADERS = {"Origin": ORIGIN}
SOLO_WS = "wss://testserver/api/v1/events/ws?after=0"


class RecordingTTS:
    """Synthetic TTS that records requested sentences and yields paced PCM."""

    def __init__(
        self,
        *,
        delay_seconds: float = 0.0,
        chunks: int = 1,
        sample_rate: int = 24000,
        supports_style: bool = False,
    ) -> None:
        self.requests: list[str] = []
        self.styles: list[str | None] = []
        self.delay_seconds = delay_seconds
        self.chunks = chunks
        self.sample_rate = sample_rate
        self.supports_style = supports_style

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(
            voices=("alloy",),
            sample_rate=self.sample_rate,
            supports_style=self.supports_style,
        )

    async def synthesize(self, request: SpeechRequest):
        self.requests.append(request.text)
        self.styles.append(request.style)
        for _ in range(self.chunks):
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)
            yield b"\x01\x00" * 100


class AudioLimitTTS:
    """Synthetic TTS that limits or fails selected sentences and records requests."""

    def __init__(
        self,
        *,
        oversized: set[str] | None = None,
        failures: dict[str, str] | None = None,
    ) -> None:
        self.requests: list[str] = []
        self.oversized = oversized or set()
        self.failures = failures or {}

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=("alloy",))

    async def synthesize(self, request: SpeechRequest):
        self.requests.append(request.text)
        failure = self.failures.get(request.text)
        if failure is not None:
            raise SpeechProviderError(failure)
        if request.text in self.oversized:
            yield b"\x01\x00" * (MAX_AUDIO_BYTES // 2 + 1)
            return
        yield b"\x01\x00" * 100


class _FixedReplyProvider:
    """Synthetic LLM that always replays configured deltas."""

    def __init__(self, deltas: tuple[str, ...]) -> None:
        self._deltas = deltas

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        provider = MockLLMProvider(model=MODEL, deltas=self._deltas)
        async with aclosing(provider.stream(request)) as stream:
            async for event in stream:
                yield event

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.CONFIRMED


def start_turn(
    client, text: str, *, speech: bool | None = None, mode: str | None = None
):
    body: dict[str, object] = {"text": text}
    if speech is not None:
        body["speech"] = speech
    if mode is not None:
        body["mode"] = mode
    return client.post(
        "/api/v1/turns",
        json=body,
        headers={**TURN_HEADERS, "Idempotency-Key": str(uuid4())},
    )


def receive_until(socket, kind: str):
    seen = []
    while True:
        event = socket.receive_json()
        if event.get("type") == "keepalive":
            continue
        seen.append(event)
        if event["type"] == kind:
            return seen


def test_text_turn_speech_streams_ephemerally_over_ws_and_never_persists(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/v1/events").json()["items"] == []
        with client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket:
            turn = start_turn(client, "음성 응답 요청", speech=True)
            assert turn.status_code == 202
            turn_id = turn.json()["id"]
            events = receive_until(socket, "speech.completed")
        speech = [event for event in events if event["type"].startswith("speech.")]
        assert [event["type"] for event in speech] == [
            "speech.chunk",
            "speech.chunk",
            "speech.completed",
        ]
        assert all(event["stream_id"] == turn_id for event in speech)
        chunks = [event for event in speech if event["type"] == "speech.chunk"]
        assert all(
            event["payload"]["format"] == "pcm_s16le"
            and event["payload"]["sample_rate"] == 24000
            and base64.b64decode(event["payload"]["audio"])
            for event in chunks
        )
        assert speech[-1]["payload"] == {"text_fallback": False}
        assert len(tts.requests) == 2
        assert tts.requests == ["모의 응답입니다. ", "메시지를 받았어요."]

        durable = client.get("/api/v1/events?after=0").json()["items"]
        assert durable
        assert all(event["type"].startswith("chat.") for event in durable)
        assert "audio" not in str(durable)
        assert all("speech." not in event["type"] for event in durable)

        # Reconnecting to the same cursor replays durable chat events only.
        with client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as replayed:
            received = []
            while True:
                event = replayed.receive_json()
                if event.get("type") == "keepalive":
                    break
                received.append(event)
        assert received == durable


def test_text_turn_speech_streams_32khz_sample_rate_when_provider_declares_it(tmp_path):
    tts = RecordingTTS(sample_rate=32000)
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "32kHz 음성 응답", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
    chunks = [event for event in events if event["type"] == "speech.chunk"]
    assert chunks
    assert all(
        event["payload"]["sample_rate"] == 32000
        and event["payload"]["format"] == "pcm_s16le"
        for event in chunks
    )
    assert events[-1]["payload"] == {"text_fallback": False}


def test_text_turn_strips_emoji_from_tts_but_keeps_chat_event_text(tmp_path):
    tts = RecordingTTS()
    reply = "잘 자요. 좋은 꿈 꾸세요. 🌙"
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider((reply,))
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "굿나잇", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
        durable = client.get("/api/v1/events?after=0").json()["items"]
    assert tts.requests == ["잘 자요. ", "좋은 꿈 꾸세요. "]
    assert all("🌙" not in text for text in tts.requests)
    assert not any(event["type"] == "voice.failed" for event in events)
    assert events[-1]["payload"] == {"text_fallback": False}
    deltas = [
        event["payload"]["text"] for event in durable if event["type"] == "chat.delta"
    ]
    assert "".join(deltas) == reply
    assert any(event["type"] == "chat.completed" for event in durable)


def test_jsonc_reply_streams_chat_stores_chat_and_speaks_voice(tmp_path):
    tts = RecordingTTS()
    chat_text = "오늘 사용한 금액은 15,600원 이에요. 감사합니다."
    voice_text = "오늘 사용한 금액은 일만오천육백원 이에요. 감사합니다."
    reply = '{"chat": "' + chat_text + '", "voice": "' + voice_text + '", "widget": []}'
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider((reply,))
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "금액 알려줘", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
        durable = client.get("/api/v1/events?after=0").json()["items"]
        messages = client.get("/api/v1/messages").json()["items"]
    assert tts.requests == [
        "오늘 사용한 금액은 일만오천육백원 이에요. ",
        "감사합니다.",
    ]
    assert not any(event["type"] == "voice.failed" for event in events)
    assert events[-1]["payload"] == {"text_fallback": False}
    chat_deltas = [
        event["payload"]["text"] for event in durable if event["type"] == "chat.delta"
    ]
    voice_deltas = [
        event["payload"]["text"] for event in durable if event["type"] == "chat.voice"
    ]
    assert "".join(chat_deltas) == chat_text
    assert "".join(voice_deltas) == voice_text
    assert any(
        message["role"] == "assistant" and message["text"] == chat_text
        for message in messages
    )


def test_emoji_only_text_reply_skips_tts_without_provider_call(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider(("🌙",))
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "불면증", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
        durable = client.get("/api/v1/events?after=0").json()["items"]
    assert tts.requests == []
    assert not any(
        event["type"] in {"speech.chunk", "voice.failed"} for event in events
    )
    assert events[-1]["payload"] == {"text_fallback": False}
    deltas = [
        event["payload"]["text"] for event in durable if event["type"] == "chat.delta"
    ]
    assert "".join(deltas) == "🌙"


def test_voice_turn_strips_emoji_from_tts_and_keeps_chat_event_text(tmp_path):
    tts = RecordingTTS()
    reply = "잘 자요. 좋은 꿈 꾸세요. 🌙"
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider((reply,))
    )
    generation = str(uuid4())
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, generation)
        assert socket.receive_json()["type"] == "voice.transcript"
        events = []
        while not events or events[-1]["type"] != "speech.completed":
            events.append(socket.receive_json())
        durable = client.get("/api/v1/events?after=0").json()["items"]
    assert tts.requests == ["잘 자요. ", "좋은 꿈 꾸세요. "]
    assert all("🌙" not in text for text in tts.requests)
    assert not any(event["type"] == "voice.failed" for event in events)
    assert events[-1]["payload"] == {"text_fallback": False}
    deltas = [
        event["payload"]["text"] for event in durable if event["type"] == "chat.delta"
    ]
    assert "".join(deltas) == reply


def test_text_turn_filters_math_and_code_fences_from_tts_only(tmp_path, caplog):
    tts = RecordingTTS()
    deltas = (
        "리만 제타 함수는 정수론의 핵심이에요.\n\n$$",
        "\n\\zeta(s) = \\sum_{n=1}^{\\infty} \\frac{1}{n^s}\n$$\n\n",
        "이 함수는 소수의 분포를 설명해요. 예를 들어 $s = 2",
        "$일 때 값이 수렴해요.\n\n```python\n",
        "def zeta(s: complex) -> complex:\n    return s\n```\n\n",
        "정리하면 🌙 수식과 코드는 목소리로 읽지 않아요.",
    )
    reply = "".join(deltas)
    app, _auth, _chat = fixture(tmp_path, tts=tts, provider=_FixedReplyProvider(deltas))
    with (
        caplog.at_level(logging.DEBUG, logger="pda_api.speech_output"),
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "리만 제타 설명해줘", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
        durable = client.get("/api/v1/events?after=0").json()["items"]
    assert tts.requests == [
        "리만 제타 함수는 정수론의 핵심이에요.\n",
        "\n\n\n이 함수는 소수의 분포를 설명해요. ",
        "예를 들어 일 때 값이 수렴해요.\n",
        "\n\n정리하면  수식과 코드는 목소리로 읽지 않아요.",
    ]
    assert not any(
        token in text
        for text in tts.requests
        for token in ("$", "```", "\\zeta", "\\sum", "\\frac", "def zeta", "🌙")
    )
    assert not any(event["type"] == "voice.failed" for event in events)
    assert events[-1]["payload"] == {"text_fallback": False}
    deltas_out = [
        event["payload"]["text"] for event in durable if event["type"] == "chat.delta"
    ]
    assert "".join(deltas_out) == reply
    assert any(event["type"] == "chat.completed" for event in durable)
    stream_logs = [
        record.getMessage()
        for record in caplog.records
        if "suppressed_bytes=" in record.getMessage()
    ]
    assert len(stream_logs) == 1
    assert "speech_text_filtered" in stream_logs[0]
    assert "않아요" not in stream_logs[0]


def test_text_turn_unclosed_code_fence_is_suppressed_and_turn_completes(tmp_path):
    tts = RecordingTTS()
    deltas = ("먼저 읽어요.\n```py", "thon\nprint(1)\n")
    reply = "".join(deltas)
    app, _auth, _chat = fixture(tmp_path, tts=tts, provider=_FixedReplyProvider(deltas))
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "코드 미종결", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
        durable = client.get("/api/v1/events?after=0").json()["items"]
    assert tts.requests == ["먼저 읽어요.\n"]
    assert all("print" not in text and "python" not in text for text in tts.requests)
    assert not any(event["type"] == "voice.failed" for event in events)
    assert events[-1]["payload"] == {"text_fallback": False}
    deltas_out = [
        event["payload"]["text"] for event in durable if event["type"] == "chat.delta"
    ]
    assert "".join(deltas_out) == reply
    assert any(event["type"] == "chat.completed" for event in durable)


def test_voice_turn_filters_math_and_code_fences_from_tts_only(tmp_path):
    tts = RecordingTTS()
    reply = "먼저 말해요. $x^2$은 수식이에요. 🌙\n```\n코드\n```\n마지막이에요."
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider((reply,))
    )
    generation = str(uuid4())
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, generation)
        assert socket.receive_json()["type"] == "voice.transcript"
        events = []
        while not events or events[-1]["type"] != "speech.completed":
            events.append(socket.receive_json())
        durable = client.get("/api/v1/events?after=0").json()["items"]
    assert tts.requests == [
        "먼저 말해요. ",
        "은 수식이에요. ",
        "\n마지막이에요.",
    ]
    assert all("$" not in text and "```" not in text for text in tts.requests)
    assert not any(event["type"] == "voice.failed" for event in events)
    assert events[-1]["payload"] == {"text_fallback": False}
    deltas_out = [
        event["payload"]["text"] for event in durable if event["type"] == "chat.delta"
    ]
    assert "".join(deltas_out) == reply


def test_text_turn_audio_limit_on_one_sentence_continues_remaining_sentences(tmp_path):
    tts = AudioLimitTTS(oversized={"긴 문장. "})
    reply = "첫 문장. 긴 문장. 마지막 문장."
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider((reply,))
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "긴 응답", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
    assert tts.requests == ["첫 문장. ", "긴 문장. ", "마지막 문장."]
    failures = [event["payload"] for event in events if event["type"] == "voice.failed"]
    assert failures == [{"stage": "tts", "code": "audio_limit"}]
    chunks = [event for event in events if event["type"] == "speech.chunk"]
    assert len(chunks) == 2
    assert events[-1]["payload"] == {"text_fallback": False}


def test_text_turn_audio_limit_on_every_sentence_reports_text_fallback(tmp_path):
    tts = AudioLimitTTS(oversized={"첫 문장. ", "둘째 문장."})
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider(("첫 문장. 둘째 문장.",))
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "모두 긴 응답", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
    assert tts.requests == ["첫 문장. ", "둘째 문장."]
    failures = [event["payload"] for event in events if event["type"] == "voice.failed"]
    assert failures == [
        {"stage": "tts", "code": "audio_limit"},
        {"stage": "tts", "code": "audio_limit"},
    ]
    assert not any(event["type"] == "speech.chunk" for event in events)
    assert events[-1]["payload"] == {"text_fallback": True}


def test_text_turn_non_audio_failure_stops_remaining_sentences(tmp_path):
    tts = AudioLimitTTS(failures={"긴 문장. ": "invalid_request"})
    reply = "첫 문장. 긴 문장. 마지막 문장."
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider((reply,))
    )
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "중간 실패", speech=True)
        assert turn.status_code == 202
        events = receive_until(socket, "speech.completed")
    assert tts.requests == ["첫 문장. ", "긴 문장. "]
    failures = [event["payload"] for event in events if event["type"] == "voice.failed"]
    assert failures == [{"stage": "tts", "code": "invalid_request"}]
    assert len([event for event in events if event["type"] == "speech.chunk"]) == 1
    assert events[-1]["payload"] == {"text_fallback": False}


def test_voice_turn_audio_limit_on_one_sentence_continues_remaining_sentences(tmp_path):
    tts = AudioLimitTTS(oversized={"긴 문장. "})
    reply = "첫 문장. 긴 문장. 마지막 문장."
    app, _auth, _chat = fixture(
        tmp_path, tts=tts, provider=_FixedReplyProvider((reply,))
    )
    generation = str(uuid4())
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, generation)
        assert socket.receive_json()["type"] == "voice.transcript"
        events = []
        while not events or events[-1]["type"] != "speech.completed":
            events.append(socket.receive_json())
    assert tts.requests == ["첫 문장. ", "긴 문장. ", "마지막 문장."]
    failures = [event["payload"] for event in events if event["type"] == "voice.failed"]
    assert failures == [{"stage": "tts", "code": "audio_limit"}]
    assert len([event for event in events if event["type"] == "speech.chunk"]) == 2
    assert events[-1]["payload"] == {"text_fallback": False}


def test_text_turn_speech_false_skips_server_tts_and_keeps_text(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with TestClient(app, base_url=ORIGIN) as client:
        response = start_turn(client, "보이스 끄고 요청", speech=False)
        assert response.status_code == 202
        for _ in range(30):
            messages = client.get("/api/v1/messages").json()["items"]
            assistant = [m for m in messages if m["role"] == "assistant"]
            if assistant and assistant[-1]["state"] == "succeeded":
                break
            time.sleep(0.1)
        assert assistant[-1]["text"] == "모의 응답입니다. 메시지를 받았어요."
        events = client.get("/api/v1/events?after=0").json()["items"]
        assert any(event["type"] == "chat.completed" for event in events)
        assert all(event["type"].startswith("chat.") for event in events)
    assert tts.requests == []


def test_text_turn_speech_defaults_to_enabled_when_omitted(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        response = start_turn(client, "기본값 확인")
        assert response.status_code == 202
        events = receive_until(socket, "speech.completed")
    assert any(event["type"] == "speech.chunk" for event in events)
    assert len(tts.requests) == 2


def test_text_speech_toggle_off_stops_current_generation_and_remaining_sentences(
    tmp_path,
):
    tts = RecordingTTS(delay_seconds=0.05, chunks=60)
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with TestClient(app, base_url=ORIGIN) as client:
        with client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket:
            response = start_turn(client, "중간에 끄기", speech=True)
            assert response.status_code == 202
            receive_until(socket, "speech.chunk")
            toggled = client.put(
                "/api/v1/speech/output",
                json={"enabled": False},
                headers={**TURN_HEADERS, "Content-Type": "application/json"},
            )
            assert toggled.status_code == 200
            assert toggled.json() == {"enabled": False}
            stopped = receive_until(socket, "speech.stopped")
            assert stopped[-1]["stream_id"] == response.json()["id"]
            assert not any(event["type"] == "speech.completed" for event in stopped)
        requests_at_stop = list(tts.requests)
        time.sleep(0.4)
    assert requests_at_stop == ["모의 응답입니다. "]
    assert tts.requests == requests_at_stop
    assert not app.state.speech_output._tasks


def test_text_turn_cancellation_stops_tts_immediately(tmp_path):
    tts = RecordingTTS(delay_seconds=0.05, chunks=60)
    app, _auth, _chat = fixture(tmp_path, tts=tts, provider=_UnconfirmedSlowProvider())
    with TestClient(app, base_url=ORIGIN) as client:
        with client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket:
            response = start_turn(client, "긴 응답", speech=True)
            assert response.status_code == 202
            turn_id = response.json()["id"]
            receive_until(socket, "speech.chunk")
            cancelled = client.put(
                f"/api/v1/turns/{turn_id}/cancellation",
                headers=TURN_HEADERS,
            )
            assert cancelled.status_code == 200
            stopped = receive_until(socket, "speech.stopped")
            assert stopped[-1]["stream_id"] == turn_id
        requests_at_cancel = list(tts.requests)
        assert requests_at_cancel == ["조각. "]
        for _ in range(30):
            messages = client.get("/api/v1/messages").json()["items"]
            assistant = [m for m in messages if m["role"] == "user"]
            if assistant and assistant[-1]["state"] == "cancelled":
                break
            time.sleep(0.1)
        assert assistant[-1]["state"] == "cancelled"
        time.sleep(0.3)
        assert tts.requests == requests_at_cancel


def test_text_turn_idempotent_replay_does_not_synthesize_twice(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    key = uuid4()
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        first = client.post(
            "/api/v1/turns",
            json={"text": "중복 요청", "speech": True},
            headers={**TURN_HEADERS, "Idempotency-Key": str(key)},
        )
        assert first.status_code == 202
        second = client.post(
            "/api/v1/turns",
            json={"text": "중복 요청", "speech": True},
            headers={**TURN_HEADERS, "Idempotency-Key": str(key)},
        )
        assert second.status_code == 202
        assert second.json()["id"] == first.json()["id"]
        receive_until(socket, "speech.completed")
    assert len(tts.requests) == 2


def test_tts_runs_outside_the_llm_slot_while_next_turn_can_finish(tmp_path):
    tts = RecordingTTS(delay_seconds=0.05, chunks=60)
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        first = start_turn(client, "첫 질문", speech=True)
        assert first.status_code == 202
        receive_until(socket, "speech.chunk")
        second = start_turn(client, "둘째 질문", speech=True)
        assert second.status_code == 202
        second_id = second.json()["id"]
        for _ in range(30):
            events = client.get("/api/v1/events?after=0").json()["items"]
            if any(
                event["stream_id"] == second_id and event["type"] == "chat.completed"
                for event in events
            ):
                break
            time.sleep(0.1)
        assert any(
            event["stream_id"] == second_id and event["type"] == "chat.completed"
            for event in events
        )


def test_voice_turn_speech_false_skips_tts(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    generation = str(uuid4())
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        socket.send_json(
            frame("voice.start", generation, 0, sample_rate=24000, speech=False)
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
        events = []
        while not events or events[-1]["type"] != "speech.completed":
            events.append(socket.receive_json())
    assert not any(event["type"] == "speech.chunk" for event in events)
    assert events[-1]["payload"] == {"text_fallback": False, "skipped": True}
    assert tts.requests == []


def test_voice_output_toggle_off_stops_current_speech_and_following_synthesis(
    tmp_path,
):
    tts = RecordingTTS(delay_seconds=0.05, chunks=60)
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    generation = str(uuid4())
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(
            "wss://testserver/api/v1/voice/ws", headers={"origin": ORIGIN}
        ) as socket,
    ):
        record(socket, generation)
        assert socket.receive_json()["type"] == "voice.transcript"
        while True:
            event = socket.receive_json()
            if event["type"] == "speech.chunk":
                break
        socket.send_json(frame("voice.output", generation, 3, speech=False))
        events = []
        while not events or events[-1]["type"] != "speech.completed":
            events.append(socket.receive_json())
        stopped_index = next(
            index
            for index, event in enumerate(events)
            if event["type"] == "speech.stopped"
        )
        assert not any(
            event["type"] == "speech.chunk" for event in events[stopped_index:]
        )
        assert events[-1]["payload"] == {"text_fallback": False, "skipped": True}
    assert tts.requests == ["모의 응답입니다. "]


def test_text_speech_events_stream_over_sse_without_cursor_ids(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    received: list[tuple[bool, dict]] = []
    errors: list[BaseException] = []
    subscribed = threading.Event()
    completed = threading.Event()

    def read_stream(client: TestClient) -> None:
        try:
            with client.stream("GET", "/api/v1/events/stream?after=0") as response:
                assert response.status_code == 200
                current_id = False
                for line in response.iter_lines():
                    if not line:
                        continue
                    subscribed.set()
                    if line.startswith("id: "):
                        current_id = True
                    elif line.startswith("data: "):
                        payload = json.loads(line.removeprefix("data: "))
                        received.append((current_id, payload))
                        current_id = False
                        if payload.get("type") == "speech.completed":
                            completed.set()
                            return
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test thread
            errors.append(exc)
            subscribed.set()
            completed.set()

    with TestClient(app, base_url=ORIGIN) as client:
        reader = threading.Thread(target=read_stream, args=(client,), daemon=True)
        reader.start()
        assert subscribed.wait(timeout=3)
        response = client.post(
            "/api/v1/turns",
            json={"text": "SSE 음성", "speech": True},
            headers={**TURN_HEADERS, "Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 202
        assert completed.wait(timeout=5)
        reader.join(timeout=5)
        assert not errors
        assert not reader.is_alive()

        speech = [
            item for has_id, item in received if item["type"].startswith("speech.")
        ]
        assert any(item["type"] == "speech.chunk" for item in speech)
        assert speech[-1]["type"] == "speech.completed"
        assert all(
            not has_id
            for has_id, item in received
            if item["type"].startswith("speech.")
        )
        assert all(
            has_id for has_id, item in received if item["type"].startswith("chat.")
        )

        durable = client.get("/api/v1/events?after=0").json()["items"]
        last_seq = durable[-1]["seq"]
        assert all(item["type"].startswith("chat.") for item in durable)
        with client.stream("GET", f"/api/v1/events/stream?after={last_seq}") as replay:
            first = ""
            for line in replay.iter_lines():
                if line:
                    first = line
                    break
            assert first == ": keepalive"


def test_text_turn_applies_emotion_voice_style_only_when_supported(tmp_path):
    from datetime import UTC, datetime

    def make_engine(chat):
        now = datetime.now(UTC)
        store = InMemoryEmotionStore(persona_id=chat.persona_id, clock=lambda: now)
        engine = EmotionEngine(store, clock=lambda: now)
        proposal = EmotionProposal(
            delta=EmotionDelta(valence=0.25),
            expression=ExpressionHint(expression="happy", voice_style="happy"),
            reason="synthetic-positive",
        )
        asyncio.run(engine.apply(chat.persona_id, uuid4(), proposal, now=now))
        asyncio.run(engine.set_expression_intensity(chat.owner_id, 1.0))
        return engine

    (tmp_path / "styled").mkdir()
    (tmp_path / "plain").mkdir()
    tts = RecordingTTS(supports_style=True)
    app, _auth, chat = fixture(tmp_path / "styled", tts=tts)
    app.state.emotion = make_engine(chat)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "음성 스타일 요청", speech=True)
        assert turn.status_code == 202
        receive_until(socket, "speech.completed")
    assert tts.styles == ["happy", "happy"]

    plain = RecordingTTS(supports_style=False)
    app, _auth, chat = fixture(tmp_path / "plain", tts=plain)
    app.state.emotion = make_engine(chat)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "스타일 미지원", speech=True)
        assert turn.status_code == 202
        receive_until(socket, "speech.completed")
    assert plain.styles == [None, None]


def test_text_turn_omits_emotion_voice_style_when_intensity_is_zero(tmp_path):
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    tts = RecordingTTS(supports_style=True)
    app, _auth, chat = fixture(tmp_path, tts=tts)
    store = InMemoryEmotionStore(persona_id=chat.persona_id, clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    asyncio.run(
        engine.apply(
            chat.persona_id,
            uuid4(),
            EmotionProposal(
                delta=EmotionDelta(valence=0.25),
                expression=ExpressionHint(expression="happy", voice_style="happy"),
                reason="synthetic-positive",
            ),
            now=now,
        )
    )
    asyncio.run(engine.set_expression_intensity(chat.owner_id, 0.0))
    app.state.emotion = engine
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        turn = start_turn(client, "강도 0", speech=True)
        assert turn.status_code == 202
        receive_until(socket, "speech.completed")
    assert tts.styles == [None, None]


def test_text_turn_sfw_mode_skips_server_tts_even_when_speech_true(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with TestClient(app, base_url=ORIGIN) as client:
        response = start_turn(client, "SFW 응답 요청", speech=True, mode="sfw")
        assert response.status_code == 202
        for _ in range(30):
            messages = client.get("/api/v1/messages").json()["items"]
            assistant = [m for m in messages if m["role"] == "assistant"]
            if assistant and assistant[-1]["state"] == "succeeded":
                break
            time.sleep(0.1)
        assert assistant[-1]["text"] == "모의 응답입니다. 메시지를 받았어요."
        events = client.get("/api/v1/events?after=0").json()["items"]
        assert any(event["type"] == "chat.completed" for event in events)
        assert all(event["type"].startswith("chat.") for event in events)
    assert tts.requests == []


def test_text_turn_normal_mode_with_speech_enabled_still_speaks(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with (
        TestClient(app, base_url=ORIGIN) as client,
        client.websocket_connect(SOLO_WS, headers={"Origin": ORIGIN}) as socket,
    ):
        response = start_turn(client, "일반 모드 확인", speech=True, mode="normal")
        assert response.status_code == 202
        events = receive_until(socket, "speech.completed")
    assert any(event["type"] == "speech.chunk" for event in events)
    assert len(tts.requests) == 2



def test_text_turn_rejects_unknown_mode_without_starting_tts(tmp_path):
    tts = RecordingTTS()
    app, _auth, _chat = fixture(tmp_path, tts=tts)
    with TestClient(app, base_url=ORIGIN) as client:
        response = start_turn(client, "잘못된 모드", speech=True, mode="unsafe")
        assert response.status_code == 422
    assert tts.requests == []
