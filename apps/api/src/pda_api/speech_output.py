"""Ephemeral speech output shared by voice and text turns.

Speech never enters the durable chat outbox. Text turns publish transient
speech events through an in-process hub subscribed by the existing realtime
event streams, so reconnect/cursor replay never replays audio.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from contextlib import aclosing, suppress
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI

from pda_api.speech_pipeline import (
    MAX_AUDIO_BYTES,
    MAX_CHUNK_BYTES,
    MAX_SENTENCE_CHARS,
    SAMPLE_RATE,
    SUPPORTED_TTS_SAMPLE_RATES,
    SynthesisResult,
    error_code,
    resolve_emotion_voice_style,
    split_sentences,
)
from pda_api.speech_pipeline import (
    SpeechUtteranceRunner as _SpeechUtteranceRunner,
)
from pda_persistence.providers import ProviderUnavailable
from pda_providers.speech import SpeechProviderError, SpeechRequest, TTSProvider
from pda_providers.speech_text import (
    speech_text_diagnostics,
    strip_non_speech_text,
)

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_AUDIO_BYTES",
    "MAX_CHUNK_BYTES",
    "MAX_SENTENCE_CHARS",
    "SAMPLE_RATE",
    "SUPPORTED_TTS_SAMPLE_RATES",
    "SpeechEventHub",
    "SpeechOutputService",
    "SpeechSubscription",
    "SynthesisResult",
    "error_code",
    "resolve_emotion_voice_style",
    "speech_event",
    "split_sentences",
    "synthesize_sentence",
]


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


async def _settle_cancelled(task: asyncio.Task[Any]) -> None:
    """Cancel and await a background task without losing host cancellation."""
    if not task.done():
        task.cancel()
    await asyncio.wait({task})
    if not task.cancelled():
        task.exception()


class SpeechSubscription:
    """One realtime stream's transient speech buffer and wakeup signal."""

    def __init__(self) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=512)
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
    """Runs phrase TTS for text turns and publishes ephemeral speech events."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self.hub = SpeechEventHub()
        self._tasks: dict[tuple[UUID, UUID], asyncio.Task[None]] = {}
        self._stops: dict[tuple[UUID, UUID], asyncio.Event] = {}
        self._started: OrderedDict[tuple[UUID, UUID], None] = OrderedDict()

    def start_turn(
        self,
        owner_id: UUID,
        turn_id: UUID,
        *,
        enabled: bool = True,
        mode: str = "normal",
    ) -> None:
        key = (owner_id, turn_id)
        if key in self._started:
            return
        self._started[key] = None
        if len(self._started) > 512:
            self._started.popitem(last=False)
        if not enabled or mode == "sfw":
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
        stop = self._stops.pop(key, None)
        task = self._tasks.pop(key, None)
        if stop is not None:
            stop.set()
        if task is None:
            return
        await _settle_cancelled(task)

    async def stop_owner(self, owner_id: UUID, reason: str = "stopped") -> None:
        """Stop every speech task owned by one owner and drop late chunks."""
        del reason
        keys = [key for key in list(self._tasks) if key[0] == owner_id]
        if not keys:
            return
        await asyncio.gather(
            *(self.stop_turn(owner_id, turn_id) for _, turn_id in keys),
            return_exceptions=True,
        )

    async def disable_owner(self, owner_id: UUID) -> None:
        await self.stop_owner(owner_id, "disabled")

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for stop in self._stops.values():
            stop.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.wait(set(tasks))
            for task in tasks:
                if not task.cancelled():
                    task.exception()
        self._tasks.clear()
        self._stops.clear()

    async def _follow(
        self, owner_id: UUID, turn_id: UUID, stop: asyncio.Event
    ) -> None:
        output_seq = 0

        async def emit(kind: str, payload: dict[str, Any]) -> None:
            nonlocal output_seq
            output_seq += 1
            self.hub.publish(
                owner_id, speech_event(turn_id, output_seq, kind, payload)
            )

        runner = _SpeechUtteranceRunner(
            self._app,
            owner_id,
            turn_id,
            generation_id=turn_id,
            emit=emit,
            cancelled=stop.is_set,
        )
        await runner.run()
