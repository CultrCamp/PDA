"""Authenticated, memory-only PTT transport connected to the existing Main queue."""

import asyncio
import base64
import binascii
import io
import logging
import wave
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException

from pda_api.speech_output import (
    SAMPLE_RATE,
    SynthesisResult,
    error_code,
    resolve_emotion_voice_style,
    split_sentences,
    synthesize_sentence,
)
from pda_persistence.auth import AuthUnavailable
from pda_persistence.chat import (
    ChatCapacity,
    ChatConflict,
    ChatMissing,
    ChatUnavailable,
)
from pda_persistence.providers import ProviderUnavailable
from pda_providers.speech import AudioSource, SpeechProviderError
from pda_providers.speech_text import SpeechTextFilter

logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = SAMPLE_RATE * 2 * 60
MAX_CHUNK_BYTES = 32768


class VoiceFrame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    type: Literal[
        "voice.start",
        "voice.audio",
        "voice.commit",
        "voice.cancel",
        "voice.output",
    ]
    generation_id: str = Field(min_length=36, max_length=36)
    seq: int = Field(ge=0, le=10000)
    payload: dict[str, Any] = Field(default_factory=dict)


class VoiceSession:
    def __init__(self, socket: WebSocket, owner_id: UUID) -> None:
        self.socket = socket
        self.owner_id = owner_id
        self.app = socket.app
        self.generation: UUID | None = None
        self.used: set[UUID] = set()
        self.input_seq = 0
        self.output_seq = 0
        self.audio = bytearray()
        self.stage = "idle"
        self.voice: str | None = None
        self.language: str | None = None
        self.style: str | None = None
        self.emotion_style: str | None = None
        self.speech_enabled = True
        self.turn_id: UUID | None = None
        self.task: asyncio.Task[None] | None = None
        self.send_lock = asyncio.Lock()
        self._turn_audio_emitted = False

    async def authorize(self) -> None:
        if (
            await self.app.state.auth.authorize(self.socket, revalidate=True)
            != self.owner_id
        ):
            raise HTTPException(401)

    async def emit(self, generation: UUID, kind: str, **payload: Any) -> None:
        async with self.send_lock:
            if self.generation != generation:
                return
            self.output_seq += 1
            await self.socket.send_json(
                {
                    "event_id": str(uuid4()),
                    "schema_version": 1,
                    "type": kind,
                    "occurred_at": datetime.now(UTC).isoformat(),
                    "trace_id": str(generation),
                    "stream_id": str(generation),
                    "seq": self.output_seq,
                    "payload": payload,
                }
            )

    async def stop(self) -> None:
        # Invalidate before awaiting: late provider chunks can no longer be emitted.
        self.generation = None
        self.audio.clear()
        self.stage = "idle"
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.turn_id is not None:
            turn_id, self.turn_id = self.turn_id, None
            await self.app.state.chat.cancel(self.owner_id, turn_id)
        # This only requests durable cancellation. The worker/Gateway alone releases
        # the LLM slot, after confirmed remote termination.

    async def provider(self, capability: Literal["stt", "tts"]):
        await self.authorize()
        injected = getattr(self.app.state, f"voice_{capability}", None)
        if injected is not None:
            return injected
        from pda_api.voice_providers import resolve_speech_provider

        return await resolve_speech_provider(self.app, self.owner_id, capability)

    async def handle(self, raw: str) -> None:
        if len(raw) > 48000:
            raise ValueError("frame_too_large")
        frame = VoiceFrame.model_validate_json(raw)
        generation = UUID(frame.generation_id)
        await self.authorize()
        data = frame.payload
        if frame.type == "voice.start":
            if frame.seq != 0 or generation in self.used or len(self.used) >= 64:
                raise ValueError("invalid_generation")
            if data.get("sample_rate", SAMPLE_RATE) != SAMPLE_RATE:
                raise ValueError("unsupported_format")
            if set(data) - {"sample_rate", "speech"}:
                raise ValueError("invalid_options")
            speech = data.get("speech", True)
            if not isinstance(speech, bool):
                raise ValueError("invalid_options")
            await self.stop()
            from pda_api.voice_providers import speech_preferences

            options = await speech_preferences(self.app, self.owner_id)
            self.generation = generation
            self.used.add(generation)
            self.input_seq = self.output_seq = 0
            self.voice = options["voice"]
            self.language = options["language"]
            self.style = options["style"]
            self.emotion_style = None
            self.speech_enabled = speech
            self.stage = "recording"
            await self.emit(
                generation, "voice.ready", sample_rate=SAMPLE_RATE, format="pcm_s16le"
            )
            return
        if generation != self.generation:
            # A delayed frame from an invalidated generation has no effect.
            return
        if frame.seq != self.input_seq + 1:
            raise ValueError("invalid_sequence")
        self.input_seq = frame.seq
        if frame.type == "voice.output":
            if set(data) != {"speech"} or not isinstance(data["speech"], bool):
                raise ValueError("invalid_options")
            self.speech_enabled = data["speech"]
            if not self.speech_enabled and self.stage == "responding":
                await self.emit(generation, "speech.stopped")
        elif frame.type == "voice.cancel":
            await self.emit(generation, "speech.stopped")
            await self.stop()
        elif frame.type == "voice.audio":
            if self.stage != "recording":
                # Audio delayed past commit/cancel is discarded without
                # tearing down the still-live generation connection.
                return
            if set(data) != {"audio"} or not isinstance(data["audio"], str):
                raise ValueError("invalid_audio")
            chunk = base64.b64decode(data["audio"], validate=True)
            if (
                not chunk
                or len(chunk) % 2
                or len(chunk) > MAX_CHUNK_BYTES
                or len(self.audio) + len(chunk) > MAX_AUDIO_BYTES
            ):
                raise ValueError("audio_limit")
            self.audio.extend(chunk)
        elif frame.type == "voice.commit":
            if self.stage != "recording" or not self.audio or data:
                raise ValueError("invalid_commit")
            self.stage = "transcribing"
            audio = bytes(self.audio)
            self.audio.clear()
            self.task = asyncio.create_task(self.transcribe(generation, audio))

    async def transcribe(self, generation: UUID, pcm: bytes) -> None:
        try:
            provider = await self.provider("stt")
            with io.BytesIO() as buffer:
                with wave.open(buffer, "wb") as audio:
                    audio.setnchannels(1)
                    audio.setsampwidth(2)
                    audio.setframerate(SAMPLE_RATE)
                    audio.writeframes(pcm)
                source = AudioSource(generation, buffer.getvalue(), self.language)
            # Each provider enforces its configured total request deadline.
            text = await provider.transcribe(source)
            stripped = text.strip() if isinstance(text, str) else ""
            if not 1 <= len(stripped) <= 4000 or not any(
                char.isalnum() for char in stripped
            ):
                raise SpeechProviderError("empty_transcript")
            if self.generation != generation:
                return
        except (SpeechProviderError, TimeoutError, ProviderUnavailable) as exc:
            if self.generation == generation:
                self.stage = "failed"
            await self.emit(
                generation, "voice.failed", stage="stt", code=error_code(exc)
            )
            return
        del pcm, source
        await self.submit_transcript(generation, text.strip())

    async def submit_transcript(self, generation: UUID, text: str) -> None:
        await self.authorize()
        self.stage = "responding"
        # Preserve the submission receipt if cancellation races the database commit.
        # Never retry a submission with an uncertain result.
        submission = asyncio.create_task(
            self.app.state.chat.submit(self.owner_id, generation, text, generation)
        )
        try:
            turn = await asyncio.shield(submission)
        except asyncio.CancelledError:
            turn = await submission
            await self.app.state.chat.cancel(self.owner_id, turn.id)
            raise
        if self.generation != generation:
            await self.app.state.chat.cancel(self.owner_id, turn.id)
            return
        self.turn_id = turn.id
        self.emotion_style = await resolve_emotion_voice_style(
            self.app, self.owner_id
        )
        await self.emit(generation, "voice.transcript", text=text)
        await self.emit(generation, "voice.turn", turn_id=str(turn.id))
        wakeup = getattr(self.app.state, "wakeup", None)
        if wakeup is not None:
            await wakeup.signal()
        await self.follow_turn(generation, turn.id)

    async def follow_turn(self, generation: UUID, turn_id: UUID) -> None:
        cursor, pending, tts_failed = 0, "", False
        speech_filter = SpeechTextFilter()
        sentence_index = 0
        failure_seen = False
        self._turn_audio_emitted = False
        try:
            while self.generation == generation:
                await self.authorize()
                batch = await self.app.state.chat.events(self.owner_id, cursor, 100)
                for event in batch:
                    cursor = event.seq
                    if event.stream_id != turn_id:
                        continue
                    if event.type == "chat.voice" and not tts_failed:
                        filtered = speech_filter.feed(event.payload.text)
                        if not self.speech_enabled:
                            pending = ""
                            continue
                        pending += filtered
                        sentences, pending = split_sentences(pending)
                        for sentence in sentences:
                            result = await self.speak(
                                generation,
                                sentence,
                                turn_id=turn_id,
                                sentence_index=sentence_index,
                            )
                            sentence_index += 1
                            if result == "cancelled":
                                pending = ""
                                break
                            if result in {"failed", "limited"}:
                                failure_seen = True
                            if result == "failed":
                                tts_failed = True
                                pending = ""
                                break
                        if tts_failed or not self.speech_enabled:
                            pending = ""
                    elif event.type in {"chat.failed", "chat.cancelled"}:
                        await self.emit(generation, "speech.stopped")
                        self.turn_id = None
                        return
                    elif event.type == "chat.completed":
                        tail = speech_filter.finish()
                        if speech_filter.suppressed_bytes:
                            logger.debug(
                                "speech_text_filtered turn_id=%s suppressed_bytes=%d",
                                turn_id,
                                speech_filter.suppressed_bytes,
                            )
                        skipped = not self.speech_enabled
                        if not tts_failed and not skipped:
                            pending += tail
                        if pending and not tts_failed and not skipped:
                            result = await self.speak(
                                generation,
                                pending,
                                turn_id=turn_id,
                                sentence_index=sentence_index,
                            )
                            if result == "failed":
                                tts_failed = True
                                failure_seen = True
                            elif result == "limited":
                                failure_seen = True
                            elif result == "cancelled":
                                skipped = True
                        self.turn_id = None
                        if skipped:
                            await self.emit(
                                generation,
                                "speech.completed",
                                text_fallback=False,
                                skipped=True,
                            )
                        else:
                            await self.emit(
                                generation,
                                "speech.completed",
                                text_fallback=(
                                    failure_seen and not self._turn_audio_emitted
                                ),
                            )
                        self.stage = "completed"
                        return
                await asyncio.sleep(0.05)
        except ChatUnavailable, ChatMissing:
            await self.emit(
                generation, "voice.failed", stage="chat", code="chat_unavailable"
            )

    async def speak(
        self,
        generation: UUID,
        sentence: str,
        *,
        turn_id: UUID | None = None,
        sentence_index: int = 0,
    ) -> SynthesisResult:
        async def provider_getter():
            return await self.provider("tts")

        async def emit_chunk(audio: str, sample_rate: int) -> None:
            if not self.speech_enabled:
                return
            await self.emit(
                generation,
                "speech.chunk",
                audio=audio,
                sample_rate=sample_rate,
                format="pcm_s16le",
            )
            self._turn_audio_emitted = True

        async def emit_failure(code: str) -> None:
            await self.emit(generation, "voice.failed", stage="tts", code=code)

        return await synthesize_sentence(
            sentence,
            provider_getter=provider_getter,
            voice=self.voice,
            language=self.language,
            style=self.style,
            emotion_style=self.emotion_style,
            emit_chunk=emit_chunk,
            emit_failure=emit_failure,
            authorize=self.authorize,
            cancelled=(
                lambda: self.generation != generation or not self.speech_enabled
            ),
            turn_id=turn_id,
            sentence_index=sentence_index,
        )


def install_voice(app: FastAPI) -> None:
    @app.websocket("/api/v1/voice/ws")
    async def voice_socket(socket: WebSocket) -> None:
        session = None
        try:
            auth = getattr(app.state, "auth", None)
            if auth is None:
                raise HTTPException(401)
            owner_id = await auth.authorize(socket)
            if getattr(app.state, "chat", None) is None:
                raise ChatUnavailable
            await socket.accept()
            session = VoiceSession(socket, owner_id)
            while True:
                await session.authorize()
                if session.task and session.task.done():
                    session.task.result()
                try:
                    raw = await asyncio.wait_for(socket.receive_text(), timeout=0.25)
                except TimeoutError:
                    continue
                await session.handle(raw)
        except ValueError, ValidationError, binascii.Error, KeyError:
            if session and session.generation:
                await session.emit(
                    session.generation,
                    "voice.failed",
                    stage="protocol",
                    code="invalid_frame",
                )
            with suppress(WebSocketDisconnect, RuntimeError):
                await socket.close(code=1008)
        except (
            HTTPException,
            AuthUnavailable,
            ChatUnavailable,
            ChatMissing,
            ChatConflict,
            ChatCapacity,
        ):
            with suppress(WebSocketDisconnect, RuntimeError):
                await socket.close(code=1008)
        except WebSocketDisconnect:
            pass
        finally:
            if session:
                with suppress(
                    ChatUnavailable, ChatMissing, WebSocketDisconnect, RuntimeError
                ):
                    await session.stop()
