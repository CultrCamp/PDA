"""Authenticated, memory-only PTT transport connected to the existing Main queue."""

from __future__ import annotations

import asyncio
import base64
import binascii
import inspect
import io
import json
import logging
import wave
from contextlib import suppress
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException

from pda_api.auth import (
    CONNECTION_DB_RECHECK_SECONDS,
    CONNECTION_REPROOF_HTM,
    CONNECTION_REPROOF_PATH,
    parse_reproof_frame,
)
from pda_api.speech_output import SAMPLE_RATE, error_code
from pda_api.speech_pipeline import (
    SpeechUtteranceRunner,
    TerminalGuard,
    active_character_context,
    record_request_failure,
)
from pda_api.speech_usage import record_speech_usage
from pda_persistence.auth import AuthUnavailable
from pda_persistence.chat import (
    ChatCapacity,
    ChatConflict,
    ChatMissing,
    ChatUnavailable,
)
from pda_persistence.providers import ProviderUnavailable
from pda_providers.speech import AudioSource, SpeechProviderError
from pda_speech import STTRequestTracker, VoiceTurnOutcome, VoiceTurnTracker
from pda_speech.instrumentation import ClientPlaybackFeedback

logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = SAMPLE_RATE * 2 * 60
MAX_CHUNK_BYTES = 32768
VOICE_USER_ACTIVITY_TYPES = frozenset(
    {"voice.start", "voice.audio", "voice.commit", "voice.cancel"}
)


def _accepts_keyword(function: Any, name: str) -> bool:
    try:
        parameters = inspect.signature(function).parameters
    except TypeError, ValueError:
        return False
    return name in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


async def _settle_cancelled(task: asyncio.Task[Any]) -> None:
    """Cancel and await a child task without losing host cancellation messages.

    ``asyncio.gather(..., return_exceptions=True)`` re-raises a child's native
    cancellation with empty args when the awaiting task is cancelled at the
    same time, which breaks anyio cancel-scope detection in the ASGI host.
    """
    if not task.done():
        task.cancel()
    await asyncio.wait({task})
    if not task.cancelled():
        task.exception()


class VoiceFrame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    type: Literal[
        "voice.start",
        "voice.audio",
        "voice.commit",
        "voice.cancel",
        "voice.output",
        "voice.playback_feedback",
    ]
    generation_id: str = Field(min_length=36, max_length=36)
    seq: int = Field(ge=0, le=10000)
    payload: dict[str, Any] = Field(default_factory=dict)


class VoiceSessionRegistry:
    """Tracks active voice sockets per owner so a character switch can stop them."""

    def __init__(self) -> None:
        self._sessions: dict[UUID, set[Any]] = {}

    def register(self, session: Any) -> None:
        self._sessions.setdefault(session.owner_id, set()).add(session)

    def unregister(self, session: Any) -> None:
        sessions = self._sessions.get(session.owner_id)
        if sessions is None:
            return
        sessions.discard(session)
        if not sessions:
            self._sessions.pop(session.owner_id, None)

    async def stop_owner(self, owner_id: UUID, reason: str = "stopped") -> None:
        del reason
        sessions = list(self._sessions.get(owner_id, ()))
        if not sessions:
            return
        await asyncio.gather(
            *(session.stop() for session in sessions), return_exceptions=True
        )


class VoiceSession:
    def __init__(
        self,
        socket: WebSocket,
        owner_id: UUID,
        *,
        binding: Any = None,
        auth: Any = None,
    ) -> None:
        self.socket = socket
        self.owner_id = owner_id
        self.app = socket.app
        self.binding = binding
        self.auth_service = auth
        self.generation: UUID | None = None
        self.used: set[UUID] = set()
        self.input_seq = 0
        self.output_seq = 0
        self.audio = bytearray()
        self.stage = "idle"
        self.mode = "normal"
        self.language: str | None = None
        self.speech_enabled = True
        self.turn_id: UUID | None = None
        self.task: asyncio.Task[None] | None = None
        self.runner: SpeechUtteranceRunner | None = None
        self.guard: TerminalGuard | None = None
        self.character_generation_id: UUID | None = None
        self.character_epoch: int | None = None
        self.has_character_context = False
        self.turn_tracker: VoiceTurnTracker | None = None
        self._turn_audio_emitted = False
        self._turn_chunks_sent = 0
        self.generation_counter = 0
        self.late_chunks_dropped = 0
        self.late_expression_dropped = 0
        self.playback_feedback: ClientPlaybackFeedback | None = None
        self.playback_feedback_invalid = False
        self._feedback_received = False
        self._defer_stop_finish = False
        self.send_lock = asyncio.Lock()

    async def authorize(self, *, record_user_activity: bool = False) -> None:
        auth = self.auth_service or getattr(self.app.state, "auth", None)
        if auth is None:
            raise HTTPException(401)
        if self.binding is not None:
            valid = await auth.connection_valid(
                session_id=self.binding.session_id,
                device_id=self.binding.device_id,
                owner_id=self.owner_id,
            )
            if not valid:
                raise HTTPException(401)
            if record_user_activity:
                await auth.record_connection_activity(self.binding.session_id)
            return
        if record_user_activity and _accepts_keyword(
            auth.authorize, "record_user_activity"
        ):
            authorized = await auth.authorize(
                self.socket,
                revalidate=True,
                record_user_activity=True,
            )
        else:
            authorized = await auth.authorize(self.socket, revalidate=True)
        if authorized != self.owner_id:
            raise HTTPException(401)

    async def send_reproof_challenge(self, challenge: str) -> None:
        auth = self.auth_service or getattr(self.app.state, "auth", None)
        expires_in = int(auth.settings.challenge_seconds) if auth is not None else 0
        htu = (
            f"{auth.settings.origin}{CONNECTION_REPROOF_PATH}"
            if auth is not None
            else ""
        )
        payload = {
            "challenge": challenge,
            "expires_in": expires_in,
            "htm": CONNECTION_REPROOF_HTM,
            "htu": htu,
        }
        async with self.send_lock:
            await self.socket.send_json(
                {
                    "type": "auth.reproof",
                    "challenge": challenge,
                    "expires_in": expires_in,
                    "htm": CONNECTION_REPROOF_HTM,
                    "htu": htu,
                    "payload": payload,
                }
            )

    def _begin_turn_tracker(self, generation: UUID) -> None:
        self.turn_tracker = VoiceTurnTracker(turn_id=str(generation))
        self._turn_audio_emitted = False
        self._turn_chunks_sent = 0

    def _mark_synth_started(self) -> None:
        if self.turn_tracker is not None:
            self.turn_tracker.mark_synth_started()

    def _begin_barge_in(self) -> None:
        self._defer_stop_finish = True
        if self.turn_tracker is not None:
            self.turn_tracker.mark_barge_in()

    def _finish_turn_tracker(self, **kwargs: Any) -> None:
        tracker = self.turn_tracker
        if tracker is None:
            return
        self.turn_tracker = None
        kwargs.setdefault("client_feedback", self.playback_feedback)
        kwargs.setdefault("feedback_invalid", self.playback_feedback_invalid)
        kwargs.setdefault("server_chunks_sent", self._turn_chunks_sent)
        kwargs.setdefault("generation", self.generation_counter)
        kwargs.setdefault("late_chunks_dropped", self.late_chunks_dropped)
        kwargs.setdefault("late_expression_dropped", self.late_expression_dropped)
        tracker.finish(**kwargs)

    def _observe_voice_event(self, kind: str, payload: dict[str, Any]) -> None:
        tracker = self.turn_tracker
        if tracker is None:
            return
        if kind == "speech.chunk":
            self._turn_chunks_sent += 1
            if not self._turn_audio_emitted:
                self._turn_audio_emitted = True
                tracker.mark_first_audio()
            return
        if kind == "speech.completed":
            skipped = bool(payload.get("skipped"))
            text_fallback = bool(payload.get("text_fallback")) or skipped
            self._finish_turn_tracker(
                outcome=(
                    VoiceTurnOutcome.FALLBACK if text_fallback else VoiceTurnOutcome.OK
                ),
                text_fallback=text_fallback,
            )
            return
        if kind == "speech.stopped":
            tracker.mark_barge_in()
            if not self._defer_stop_finish:
                tracker.mark_stopped()
                self._finish_turn_tracker(barge_in=True)
            return
        if kind == "voice.failed":
            stage = payload.get("stage")
            raw_reason = payload.get("code")
            reason = raw_reason if isinstance(raw_reason, str) else None
            if stage == "tts" and not self._turn_audio_emitted:
                self._finish_turn_tracker(text_fallback=True, reason=reason)
            else:
                self._finish_turn_tracker(failed=True, reason=reason)

    async def emit(self, generation: UUID, kind: str, **payload: Any) -> None:
        async with self.send_lock:
            if self.generation != generation:
                if kind == "speech.chunk":
                    self.late_chunks_dropped += 1
                elif kind == "voice.plan":
                    self.late_expression_dropped += 1
                return
            self._observe_voice_event(kind, payload)
            data = dict(payload)
            if self.has_character_context and kind in {
                "voice.plan",
                "speech.chunk",
                "speech.completed",
                "speech.stopped",
                "voice.failed",
            }:
                data.setdefault(
                    "character_generation_id",
                    str(self.character_generation_id)
                    if self.character_generation_id is not None
                    else None,
                )
                data.setdefault("character_epoch", self.character_epoch)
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
                    "payload": data,
                }
            )

    async def stop(self) -> None:
        self._begin_barge_in()
        # Invalidate before awaiting: late provider chunks can no longer be emitted.
        self.generation = None
        self.audio.clear()
        self.stage = "idle"
        if self.task:
            task, self.task = self.task, None
            await _settle_cancelled(task)
        self.runner = None
        self.guard = None
        if self.turn_tracker is not None:
            self.turn_tracker.mark_stopped()
            self._finish_turn_tracker(barge_in=True)
        self._defer_stop_finish = False
        if self.turn_id is not None:
            turn_id, self.turn_id = self.turn_id, None
            await self.app.state.chat.cancel(self.owner_id, turn_id)
        # This only requests durable cancellation. The worker/Gateway alone releases
        # the LLM slot, after confirmed remote termination.

    async def provider_target(self, capability: Literal["stt", "tts"]):
        await self.authorize()
        injected = getattr(self.app.state, f"voice_{capability}", None)
        if injected is not None:
            from pda_api.voice_providers import SpeechProviderTarget

            return SpeechProviderTarget(
                provider=injected,
                adapter_type="injected",
                model="",
                voice=None,
                character=None,
                provider_id=None,
                provider_key="injected",
            )
        from pda_api.voice_providers import resolve_speech_target

        return await resolve_speech_target(self.app, self.owner_id, capability)

    async def provider(self, capability: Literal["stt", "tts"]):
        target = await self.provider_target(capability)
        return target.provider

    async def handle(self, raw: str) -> None:
        if len(raw) > 48000:
            raise ValueError("frame_too_large")
        frame = VoiceFrame.model_validate_json(raw)
        generation = UUID(frame.generation_id)
        await self.authorize(
            record_user_activity=frame.type in VOICE_USER_ACTIVITY_TYPES
        )
        data = frame.payload
        if frame.type == "voice.start":
            if frame.seq != 0 or generation in self.used or len(self.used) >= 64:
                raise ValueError("invalid_generation")
            if data.get("sample_rate", SAMPLE_RATE) != SAMPLE_RATE:
                raise ValueError("unsupported_format")
            if set(data) - {"sample_rate", "speech", "mode"}:
                raise ValueError("invalid_options")
            speech = data.get("speech", True)
            if not isinstance(speech, bool):
                raise ValueError("invalid_options")
            raw_mode = data.get("mode", "normal")
            mode = (
                raw_mode
                if isinstance(raw_mode, str) and raw_mode in {"normal", "sfw"}
                else "normal"
            )
            await self.stop()
            from pda_api.voice_providers import speech_preferences

            options = await speech_preferences(self.app, self.owner_id)
            (
                character,
                character_generation,
                character_epoch,
            ) = await active_character_context(self.app, self.owner_id)
            self.character_generation_id = character_generation
            self.character_epoch = character_epoch
            self.has_character_context = (
                character is not None or character_generation is not None
            )
            self.generation = generation
            self.generation_counter += 1
            self.late_chunks_dropped = 0
            self.late_expression_dropped = 0
            self.playback_feedback = None
            self.playback_feedback_invalid = False
            self._feedback_received = False
            self.used.add(generation)
            self.input_seq = self.output_seq = 0
            self.mode = mode
            self.language = options["language"]
            self.speech_enabled = speech and mode == "normal"
            self.stage = "recording"
            await self.emit(
                generation,
                "voice.ready",
                sample_rate=SAMPLE_RATE,
                format="pcm_s16le",
            )
            return
        if generation != self.generation:
            # A delayed frame from an invalidated generation has no effect.
            if frame.type == "voice.audio":
                self.late_chunks_dropped += 1
            return
        if frame.seq != self.input_seq + 1:
            raise ValueError("invalid_sequence")
        self.input_seq = frame.seq
        if frame.type == "voice.output":
            if set(data) != {"speech"} or not isinstance(data["speech"], bool):
                raise ValueError("invalid_options")
            self.speech_enabled = data["speech"] and self.mode == "normal"
            if not self.speech_enabled and self.stage == "responding":
                if self.guard is not None:
                    await self.guard.emit_speech_stopped()
                else:
                    await self.emit(generation, "speech.stopped")
        elif frame.type == "voice.cancel":
            self._begin_barge_in()
            if self.guard is not None:
                await self.guard.terminate_stopped()
            else:
                await self.emit(generation, "speech.stopped")
            await self.stop()
        elif frame.type == "voice.playback_feedback":
            # First feedback frame for this generation wins; duplicates are ignored
            # so repeated or retried frames never overwrite or double-count.
            if self._feedback_received:
                return
            self._feedback_received = True
            try:
                self.playback_feedback = ClientPlaybackFeedback.from_payload(data)
            except (TypeError, ValueError):
                self.playback_feedback = None
                self.playback_feedback_invalid = True
            else:
                self.playback_feedback_invalid = False
        elif frame.type == "voice.audio":
            if self.stage != "recording":
                # Audio delayed past commit/cancel is discarded without
                # tearing down the still-live generation connection.
                self.late_chunks_dropped += 1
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
            self._begin_turn_tracker(generation)
            audio = bytes(self.audio)
            self.audio.clear()
            self.task = asyncio.create_task(self.transcribe(generation, audio))

    async def transcribe(self, generation: UUID, pcm: bytes) -> None:
        started = monotonic()
        audio_seconds = round(len(pcm) / (SAMPLE_RATE * 2), 6)
        tracker = STTRequestTracker(
            audio_duration_ms=max(0, round(len(pcm) * 1000 / (SAMPLE_RATE * 2)))
        )
        tracker.started()
        tracker.record_chunk(pcm)
        target = None
        try:
            target = await self.provider_target("stt")
            provider = target.provider
            tracker.set_identifiers(
                provider=target.adapter_type,
                model=target.model or None,
            )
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
            tracker.finished(transcript=text)
            await record_speech_usage(
                self.app,
                self.owner_id,
                capability="stt",
                target=target,
                request_id=generation,
                outcome="succeeded",
                error_code=None,
                audio_seconds=audio_seconds,
                measured=True,
                latency_ms=int((monotonic() - started) * 1000),
                model=target.model or None,
            )
            if self.generation != generation:
                return
        except (SpeechProviderError, TimeoutError, ProviderUnavailable) as exc:
            record_request_failure(tracker, exc)
            if target is not None:
                await record_speech_usage(
                    self.app,
                    self.owner_id,
                    capability="stt",
                    target=target,
                    request_id=generation,
                    outcome="timeout" if isinstance(exc, TimeoutError) else "failed",
                    error_code=error_code(exc),
                    audio_seconds=audio_seconds,
                    measured=True,
                    latency_ms=int((monotonic() - started) * 1000),
                    model=target.model or None,
                )
            if self.generation == generation:
                self.stage = "failed"
            await self.emit(
                generation, "voice.failed", stage="stt", code=error_code(exc)
            )
            return
        except asyncio.CancelledError:
            tracker.failed(reason="cancelled")
            if target is not None:
                await record_speech_usage(
                    self.app,
                    self.owner_id,
                    capability="stt",
                    target=target,
                    request_id=generation,
                    outcome="cancelled",
                    error_code=None,
                    audio_seconds=audio_seconds,
                    measured=True,
                    latency_ms=int((monotonic() - started) * 1000),
                    model=target.model or None,
                )
            raise
        except Exception as exc:
            record_request_failure(tracker, exc)
            if target is not None:
                await record_speech_usage(
                    self.app,
                    self.owner_id,
                    capability="stt",
                    target=target,
                    request_id=generation,
                    outcome="failed",
                    error_code=error_code(exc),
                    audio_seconds=audio_seconds,
                    measured=True,
                    latency_ms=int((monotonic() - started) * 1000),
                    model=target.model or None,
                )
            raise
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
        await self.emit(generation, "voice.transcript", text=text)
        await self.emit(generation, "voice.turn", turn_id=str(turn.id))
        wakeup = getattr(self.app.state, "wakeup", None)
        if wakeup is not None:
            await wakeup.signal()
        await self.follow_turn(generation, turn.id)

    async def follow_turn(self, generation: UUID, turn_id: UUID) -> None:
        async def emit(kind: str, payload: dict[str, Any]) -> None:
            await self.emit(generation, kind, **payload)

        def on_completed() -> None:
            if self.turn_id == turn_id:
                self.turn_id = None
                self.stage = "completed"

        def on_chat_ended() -> None:
            if self.turn_id == turn_id:
                self.turn_id = None

        runner = SpeechUtteranceRunner(
            self.app,
            self.owner_id,
            turn_id,
            generation_id=generation,
            emit=emit,
            authorize=self.authorize,
            cancelled=lambda: self.generation != generation,
            speech_enabled=lambda: self.speech_enabled,
            on_completed=on_completed,
            on_chat_ended=on_chat_ended,
        )
        self.runner = runner
        self.guard = runner.guard
        self._mark_synth_started()
        try:
            await runner.run()
        finally:
            if self.runner is runner:
                self.runner = None
                self.guard = None


def install_voice(app: FastAPI) -> None:
    registry = getattr(app.state, "voice_sessions", None)
    if not isinstance(registry, VoiceSessionRegistry):
        registry = VoiceSessionRegistry()
        app.state.voice_sessions = registry

    @app.websocket("/api/v1/voice/ws")
    async def voice_socket(socket: WebSocket) -> None:
        session = None
        receive: asyncio.Task[str] | None = None
        registration = None
        try:
            auth = getattr(app.state, "auth", None)
            if auth is None:
                raise HTTPException(401)
            binding = await auth.authorize_connection(socket, purpose="voice_ws")
            owner_id = binding.owner_id
            if getattr(app.state, "chat", None) is None:
                raise ChatUnavailable
            await socket.accept()
            session = VoiceSession(
                socket, owner_id, binding=binding, auth=auth
            )
            registry.register(session)
            registration = auth.register_connection(
                binding.session_id, binding.device_id, binding.owner_id
            )
            revocation_event = registration.event
            loop = asyncio.get_running_loop()
            last_db_check = loop.time()
            last_reproof = loop.time()
            reproof_challenge: str | None = None
            reproof_deadline: float | None = None
            while True:
                now_mono = loop.time()
                if revocation_event.is_set():
                    raise HTTPException(401)
                if (
                    reproof_challenge is not None
                    and reproof_deadline is not None
                    and now_mono >= reproof_deadline
                ):
                    raise HTTPException(401)
                if now_mono - last_db_check >= CONNECTION_DB_RECHECK_SECONDS:
                    last_db_check = now_mono
                    if not await auth.connection_valid(
                        session_id=binding.session_id,
                        device_id=binding.device_id,
                        owner_id=binding.owner_id,
                    ):
                        raise HTTPException(401)
                if (
                    reproof_challenge is None
                    and binding.via_ticket
                    and binding.binding_level >= 1
                    and binding.session_id is not None
                    and binding.device_id is not None
                    and now_mono - last_reproof
                    >= auth.settings.connection_reproof_seconds
                ):
                    challenge = await auth.issue_connection_reproof_challenge(
                        binding.session_id, binding.device_id
                    )
                    reproof_challenge = challenge
                    reproof_deadline = now_mono + float(
                        min(
                            int(auth.settings.challenge_seconds),
                            int(auth.settings.connection_reproof_seconds),
                        )
                    )
                    await session.send_reproof_challenge(challenge)
                await session.authorize()
                if session.task and session.task.done():
                    with suppress(asyncio.CancelledError):
                        session.task.result()
                if receive is None:
                    receive = asyncio.create_task(socket.receive_text())
                done, _ = await asyncio.wait({receive}, timeout=0.25)
                if not done:
                    continue
                raw = receive.result()
                receive = None
                try:
                    message = json.loads(raw)
                except ValueError:
                    message = None
                fields = parse_reproof_frame(message)
                if fields is not None:
                    challenge_value, proof_value = fields
                    if reproof_challenge is not None:
                        assert (
                            binding.session_id is not None
                            and binding.device_id is not None
                        )
                        if challenge_value == reproof_challenge and proof_value:
                            try:
                                verified = await auth.verify_connection_reproof(
                                    binding.session_id,
                                    binding.device_id,
                                    challenge_value,
                                    proof_value,
                                )
                            except HTTPException, AuthUnavailable:
                                verified = False
                            if not verified:
                                raise HTTPException(401)
                            reproof_challenge = None
                            reproof_deadline = None
                            last_reproof = loop.time()
                        else:
                            raise HTTPException(401)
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
            if receive is not None:
                with suppress(WebSocketDisconnect, RuntimeError):
                    await _settle_cancelled(receive)
            if registration is not None:
                registration.unregister()
            if session:
                registry.unregister(session)
                with suppress(
                    ChatUnavailable,
                    ChatMissing,
                    WebSocketDisconnect,
                    RuntimeError,
                ):
                    await session.stop()
