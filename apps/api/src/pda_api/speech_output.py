"""Ephemeral speech output shared by voice and text turns.

Speech never enters the durable chat outbox. Text turns publish transient
speech events through an in-process hub subscribed by the existing realtime
event streams, so reconnect/cursor replay never replays audio.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from contextlib import aclosing, suppress
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import FastAPI

from pda_api.voice_providers import (
    SpeechPreferences,
    resolve_speech_provider,
    speech_preferences,
)
from pda_persistence.chat import ChatMissing, ChatUnavailable
from pda_persistence.providers import ProviderUnavailable
from pda_providers.speech import SpeechProviderError, SpeechRequest, TTSProvider
from pda_providers.speech_text import (
    SpeechTextFilter,
    speech_text_diagnostics,
    strip_non_speech_text,
)

logger = logging.getLogger(__name__)

# Realtime microphone input validation only (voice.py voice.start); TTS output
# sample rates are validated against SUPPORTED_TTS_SAMPLE_RATES below.
SAMPLE_RATE = 24000
SUPPORTED_TTS_SAMPLE_RATES = frozenset({24000, 32000})
MAX_CHUNK_BYTES = 8192
MAX_AUDIO_BYTES = SAMPLE_RATE * 2 * 60
MAX_SENTENCE_CHARS = 300
_SENTENCE_BOUNDARY = re.compile(r"[.!?。！？](?:\s|$)")

type SynthesisResult = Literal["ok", "failed", "cancelled", "limited"]


def split_sentences(pending: str) -> tuple[list[str], str]:
    """Split streamed text into sentences exactly as the voice path does."""
    sentences: list[str] = []
    while pending:
        match = _SENTENCE_BOUNDARY.search(pending)
        cut = (
            match.end()
            if match
            else MAX_SENTENCE_CHARS
            if len(pending) >= MAX_SENTENCE_CHARS
            else 0
        )
        if not cut:
            break
        sentences.append(pending[:cut])
        pending = pending[cut:]
    return sentences, pending


def speech_event(
    stream_id: UUID,
    seq: int,
    kind: str,
    payload: dict[str, Any],
    *,
    trace_id: UUID | None = None,
) -> dict[str, Any]:
    return {
        "event_id": str(uuid4()),
        "schema_version": 1,
        "type": kind,
        "occurred_at": datetime.now(UTC).isoformat(),
        "trace_id": str(trace_id if trace_id is not None else stream_id),
        "stream_id": str(stream_id),
        "seq": seq,
        "payload": payload,
    }


def error_code(exc: Exception) -> str:
    return exc.code if isinstance(exc, SpeechProviderError) else "provider_unavailable"


async def resolve_emotion_voice_style(app: FastAPI, owner_id: UUID) -> str | None:
    """Return the validated voice style for the current emotion expression, if strong enough."""
    service = getattr(app.state, "emotion", None)
    if service is None:
        return None
    try:
        snapshot = await service.snapshot_for_owner(owner_id)
        setting = await service.get_expression_intensity(owner_id)
    except Exception:  # noqa: BLE001 - speech must degrade cleanly.
        logger.debug("emotion_voice_style_unavailable", exc_info=False)
        return None
    plan = snapshot.expression
    if plan.voice_style == "normal":
        return None
    if plan.intensity * setting < 0.15:
        return None
    return plan.voice_style


async def synthesize_sentence(
    sentence: str,
    *,
    provider_getter: Callable[[], Awaitable[TTSProvider]],
    voice: str | None,
    language: str | None,
    style: str | None,
    emotion_style: str | None = None,
    emit_chunk: Callable[[str, int], Awaitable[None]],
    emit_failure: Callable[[str], Awaitable[None]],
    authorize: Callable[[], Awaitable[None]] | None = None,
    cancelled: Callable[[], bool] | None = None,
    turn_id: UUID | None = None,
    sentence_index: int = 0,
) -> SynthesisResult:
    """Synthesize one sentence and emit base64 PCM chunks with bounded size."""
    is_cancelled = cancelled or (lambda: False)
    if is_cancelled():
        return "cancelled"
    spoken = strip_non_speech_text(sentence)
    if spoken != sentence:
        logger.debug(
            "speech_text_filtered turn_id=%s sentence_index=%d removed=%d remaining=%d",
            turn_id if turn_id is not None else "-",
            sentence_index,
            len(sentence) - len(spoken),
            len(spoken),
        )
    if not spoken:
        return "ok"
    request_id: UUID | None = None
    try:
        provider = await provider_getter()
        if is_cancelled():
            return "cancelled"
        caps = await provider.capabilities()
        if (
            caps.audio_format != "pcm_s16le"
            or caps.sample_rate not in SUPPORTED_TTS_SAMPLE_RATES
        ):
            raise SpeechProviderError("unsupported_format")
        if voice is not None and voice not in caps.voices:
            raise SpeechProviderError("unsupported_option")
        resolved_style = (
            emotion_style if (emotion_style and caps.supports_style) else style
        )
        if resolved_style and not caps.supports_style:
            # Capability loss degrades expression instead of failing synthesis.
            resolved_style = None
        request_id = uuid4()
        request = SpeechRequest(
            request_id,
            spoken,
            voice,
            language if caps.supports_language else None,
            resolved_style,
        )
        emitted = 0
        max_audio_bytes = caps.sample_rate * 2 * 60
        async with aclosing(provider.synthesize(request)) as stream:
            async for audio in stream:
                if is_cancelled():
                    return "cancelled"
                if not audio or len(audio) % 2:
                    raise SpeechProviderError("invalid_audio")
                emitted += len(audio)
                if emitted > max_audio_bytes:
                    raise SpeechProviderError("audio_limit")
                if authorize is not None:
                    await authorize()
                for start in range(0, len(audio), MAX_CHUNK_BYTES):
                    if is_cancelled():
                        return "cancelled"
                    await emit_chunk(
                        base64.b64encode(
                            audio[start : start + MAX_CHUNK_BYTES]
                        ).decode(),
                        caps.sample_rate,
                    )
        if is_cancelled():
            return "cancelled"
        if not emitted:
            raise SpeechProviderError("empty_audio")
        return "ok"
    except (SpeechProviderError, TimeoutError, ProviderUnavailable) as exc:
        if is_cancelled():
            return "cancelled"
        code = error_code(exc)
        logger.warning(
            "speech_tts_failed turn_id=%s sentence_index=%d request_id=%s %s code=%s error=%s",
            turn_id if turn_id is not None else "-",
            sentence_index,
            request_id if request_id is not None else "-",
            speech_text_diagnostics(spoken),
            code,
            type(exc).__name__,
        )
        await emit_failure(code)
        return "limited" if code == "audio_limit" else "failed"


class SpeechSubscription:
    """One realtime stream's transient speech buffer and wakeup signal."""

    def __init__(self) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=256)
        self._wakeup = asyncio.Event()

    def push(self, event: dict[str, Any]) -> None:
        self._events.append(event)
        self._wakeup.set()

    def drain(self) -> list[dict[str, Any]]:
        self._wakeup.clear()
        items = list(self._events)
        self._events.clear()
        return items

    async def wait(self, timeout: float) -> None:
        if self._events:
            return
        with suppress(TimeoutError):
            await asyncio.wait_for(self._wakeup.wait(), timeout=timeout)


class SpeechEventHub:
    """In-memory fan-out of transient speech events per owner."""

    def __init__(self) -> None:
        self._subscriptions: dict[UUID, list[SpeechSubscription]] = {}

    def subscribe(self, owner_id: UUID) -> SpeechSubscription:
        subscription = SpeechSubscription()
        self._subscriptions.setdefault(owner_id, []).append(subscription)
        return subscription

    def unsubscribe(self, owner_id: UUID, subscription: SpeechSubscription) -> None:
        subscriptions = self._subscriptions.get(owner_id)
        if not subscriptions:
            return
        with suppress(ValueError):
            subscriptions.remove(subscription)
        if not subscriptions:
            self._subscriptions.pop(owner_id, None)

    def publish(self, owner_id: UUID, event: dict[str, Any]) -> None:
        for subscription in list(self._subscriptions.get(owner_id, ())):
            subscription.push(event)


class SpeechOutputService:
    """Runs sentence TTS for text turns and publishes ephemeral speech events."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self.hub = SpeechEventHub()
        self._tasks: dict[tuple[UUID, UUID], asyncio.Task[None]] = {}
        self._stops: dict[tuple[UUID, UUID], asyncio.Event] = {}
        self._started: OrderedDict[tuple[UUID, UUID], None] = OrderedDict()

    def start_turn(self, owner_id: UUID, turn_id: UUID, *, enabled: bool) -> None:
        key = (owner_id, turn_id)
        if key in self._started:
            return
        self._started[key] = None
        if len(self._started) > 512:
            self._started.popitem(last=False)
        if not enabled:
            return
        stop = asyncio.Event()
        task = asyncio.create_task(self._follow(owner_id, turn_id, stop))
        self._tasks[key] = task
        self._stops[key] = stop

        def _remove(done: asyncio.Task[None], key: tuple[UUID, UUID] = key) -> None:
            if self._tasks.get(key) is done:
                self._tasks.pop(key, None)
                self._stops.pop(key, None)

        task.add_done_callback(_remove)

    async def stop_turn(self, owner_id: UUID, turn_id: UUID) -> None:
        key = (owner_id, turn_id)
        stop = self._stops.get(key)
        task = self._tasks.get(key)
        if stop is None or task is None:
            return
        stop.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def disable_owner(self, owner_id: UUID) -> None:
        keys = [key for key in list(self._tasks) if key[0] == owner_id]
        if not keys:
            return
        await asyncio.gather(
            *(self.stop_turn(owner_id, turn_id) for _, turn_id in keys),
            return_exceptions=True,
        )

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for stop in self._stops.values():
            stop.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._stops.clear()

    async def _synthesize(
        self,
        owner_id: UUID,
        sentence: str,
        prefs: SpeechPreferences,
        emit_chunk: Callable[[str, int], Awaitable[None]],
        emit_failure: Callable[[str], Awaitable[None]],
        stop: asyncio.Event,
        *,
        turn_id: UUID,
        sentence_index: int,
        emotion_style: str | None = None,
    ) -> SynthesisResult:
        app = self._app

        async def provider_getter() -> TTSProvider:
            return cast(
                TTSProvider, await resolve_speech_provider(app, owner_id, "tts")
            )

        return await synthesize_sentence(
            sentence,
            provider_getter=provider_getter,
            voice=prefs["voice"],
            language=prefs["language"],
            style=prefs["style"],
            emotion_style=emotion_style,
            emit_chunk=emit_chunk,
            emit_failure=emit_failure,
            cancelled=stop.is_set,
            turn_id=turn_id,
            sentence_index=sentence_index,
        )

    async def _follow(self, owner_id: UUID, turn_id: UUID, stop: asyncio.Event) -> None:
        store = getattr(self._app.state, "chat", None)
        if store is None:
            return
        output_seq = 0
        stopped = False

        def emit(kind: str, **payload: Any) -> None:
            nonlocal output_seq
            output_seq += 1
            self.hub.publish(owner_id, speech_event(turn_id, output_seq, kind, payload))

        def emit_stopped() -> None:
            nonlocal stopped
            if stopped:
                return
            stopped = True
            emit("speech.stopped")

        audio_emitted = False
        failure_seen = False

        async def emit_chunk(audio: str, sample_rate: int) -> None:
            nonlocal audio_emitted
            if stop.is_set():
                raise asyncio.CancelledError
            audio_emitted = True
            emit(
                "speech.chunk",
                audio=audio,
                sample_rate=sample_rate,
                format="pcm_s16le",
            )

        async def emit_failure(code: str) -> None:
            nonlocal failure_seen
            failure_seen = True
            emit("voice.failed", stage="tts", code=code)

        try:
            try:
                prefs: SpeechPreferences = await speech_preferences(self._app, owner_id)
            except ProviderUnavailable:
                prefs = SpeechPreferences(voice=None, language="ko", style=None)
            emotion_style = await resolve_emotion_voice_style(self._app, owner_id)
            cursor = 0
            pending = ""
            speech_filter = SpeechTextFilter()
            sentence_index = 0
            tts_failed = False
            while True:
                if stop.is_set():
                    emit_stopped()
                    return
                batch = await store.events(owner_id, cursor, 100)
                for event in batch:
                    cursor = event.seq
                    if event.stream_id != turn_id:
                        continue
                    if event.type == "chat.delta" and not tts_failed:
                        if stop.is_set():
                            emit_stopped()
                            return
                        pending += speech_filter.feed(event.payload.text)
                        sentences, pending = split_sentences(pending)
                        for sentence in sentences:
                            result = await self._synthesize(
                                owner_id,
                                sentence,
                                prefs,
                                emit_chunk,
                                emit_failure,
                                stop,
                                turn_id=turn_id,
                                sentence_index=sentence_index,
                                emotion_style=emotion_style,
                            )
                            sentence_index += 1
                            if result == "cancelled":
                                emit_stopped()
                                return
                            if result == "limited":
                                continue
                            if result == "failed":
                                tts_failed = True
                                pending = ""
                                break
                    elif event.type in {"chat.failed", "chat.cancelled"}:
                        emit_stopped()
                        return
                    elif event.type == "chat.completed":
                        tail = speech_filter.finish()
                        if speech_filter.suppressed_bytes:
                            logger.debug(
                                "speech_text_filtered turn_id=%s suppressed_bytes=%d",
                                turn_id,
                                speech_filter.suppressed_bytes,
                            )
                        if not tts_failed:
                            pending += tail
                        if pending and not tts_failed:
                            result = await self._synthesize(
                                owner_id,
                                pending,
                                prefs,
                                emit_chunk,
                                emit_failure,
                                stop,
                                turn_id=turn_id,
                                sentence_index=sentence_index,
                                emotion_style=emotion_style,
                            )
                            if result == "cancelled":
                                emit_stopped()
                                return
                            if result == "failed":
                                tts_failed = True
                        emit(
                            "speech.completed",
                            text_fallback=failure_seen and not audio_emitted,
                        )
                        return
                if len(batch) < 100:
                    await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            emit_stopped()
            raise
        except ChatUnavailable, ChatMissing:
            emit("voice.failed", stage="chat", code="chat_unavailable")
        except Exception as exc:  # noqa: BLE001 - follower errors must not escape.
            logging.getLogger(__name__).warning(
                "text_speech_failed error=%s", type(exc).__name__
            )
