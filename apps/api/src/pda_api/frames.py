"""Non-persistent camera/screen frame analysis transport and memory-only store (FR-17, #34)."""

import asyncio
import base64
import binascii
import json
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pda_api.server_locale import current_locale
from pda_api.vision_providers import resolve_vision_target
from pda_attachments import DEFAULT_LIMITS, AttachmentError
from pda_attachments.image import image_dimensions, sniff_image
from pda_attachments.text import clean_text
from pda_persistence.i18n import translate_server_message
from pda_providers.vision import (
    DEFAULT_VISION_PROMPT,
    VisionAuthenticationError,
    VisionProviderError,
    VisionQueueFullError,
    VisionRateLimitError,
    VisionRequest,
    VisionTimeoutError,
)

logger = logging.getLogger(__name__)

MAX_FRAME_BODY_BYTES = 2_202_010  # 2.1 MiB request envelope limit
MAX_FRAME_BYTES = 1_572_864  # 1.5 MiB decoded image limit
MAX_FRAME_EDGE_PX = 1280
MAX_FRAME_PIXELS = 1_000_000
FRAME_ANALYSIS_TTL_SECONDS = 120.0
MAX_FRAME_ANALYSES_PER_OWNER = 8
MAX_FRAMES_PER_MINUTE = 12
MIN_FRAME_INTERVAL_SECONDS = 0.5
FRAME_RATE_WINDOW_SECONDS = 60.0
FRAME_SESSION_TTL_SECONDS = 300.0
MAX_FRAME_SESSIONS_PER_OWNER = 32

FRAME_ERROR_MESSAGES: dict[str, str] = {
    "invalid_request": "프레임 요청 형식을 확인해 주세요.",
    "invalid_frame": "프레임 이미지를 해석할 수 없습니다.",
    "frame_too_large": "프레임 크기가 제한을 초과했습니다.",
    "frame_dimensions_too_large": "프레임 해상도가 제한을 초과했습니다.",
    "unsupported_frame_type": "지원하지 않는 프레임 형식입니다.",
    "frame_type_mismatch": "선언한 형식과 실제 프레임 내용이 일치하지 않습니다.",
    "frame_rate_limited": "프레임 분석 요청이 너무 잦습니다.",
    "frame_out_of_order": "프레임 순서가 올바르지 않습니다.",
    "frame_in_progress": "이전 프레임을 분석하고 있습니다.",
    "capture_cancelled": "종료된 캡처 세션입니다.",
    "vision_unavailable": "Vision 분석 기능을 사용할 수 없습니다.",
    "vision_busy": "Vision 분석 대기열이 가득 찼습니다.",
    "vision_timeout": "Vision 분석 시간이 초과되었습니다.",
    "vision_rate_limited": "Vision 제공자가 요청을 제한했습니다.",
    "vision_auth_failed": "Vision 제공자 인증에 실패했습니다.",
    "vision_failed": "Vision 분석에 실패했습니다.",
    "client_disconnected": "클라이언트 연결이 종료되었습니다.",
}


class FrameAnalysisError(Exception):
    """A rejected frame or failed transient analysis with a stable HTTP error code."""

    def __init__(
        self, code: str, status: int = 422, message: str | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.message = message or FRAME_ERROR_MESSAGES.get(
            code, "프레임 요청을 처리할 수 없습니다."
        )


@dataclass(frozen=True, slots=True)
class FrameAnalysisRecord:
    """Transient analysis metadata and text. Text is never included in repr/logs."""

    owner_id: UUID
    conversation_id: UUID
    turn_idempotency_key: UUID
    capture_session_id: UUID
    text: str = field(repr=False)
    mime: str = "image/jpeg"
    model: str = ""
    analysis_id: UUID = field(default_factory=uuid4)
    source: Literal["vision"] = "vision"
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = field(
        default_factory=lambda: (
            datetime.now(UTC) + timedelta(seconds=FRAME_ANALYSIS_TTL_SECONDS)
        )
    )

    def __repr__(self) -> str:
        return (
            "FrameAnalysisRecord("
            f"analysis_id={self.analysis_id!r}, owner_id={self.owner_id!r}, "
            f"conversation_id={self.conversation_id!r}, "
            f"turn_idempotency_key={self.turn_idempotency_key!r}, "
            f"capture_session_id={self.capture_session_id!r}, mime={self.mime!r}, "
            f"model={self.model!r}, source={self.source!r}, "
            f"created_at={self.created_at!r}, expires_at={self.expires_at!r})"
        )


class FrameInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    capture_session_id: UUID
    frame_seq: int = Field(ge=1)
    source: Literal["camera", "screen"]
    conversation_id: UUID
    turn_idempotency_key: UUID
    mime: Literal["image/jpeg", "image/webp", "image/png"]
    image_base64: str


class VisionCapabilitiesView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: bool


class FrameAnalysisView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    analysis_id: UUID
    status: Literal["ok"] = "ok"
    source: Literal["vision"] = "vision"
    model: str
    expires_at: datetime


@dataclass
class _CaptureSessionState:
    last_frame_seq: int = 0
    in_flight: bool = False
    task: asyncio.Task[Any] | None = None
    cancelled: bool = False
    last_activity: float = 0.0


@dataclass
class _OwnerRateState:
    timestamps: list[float] = field(default_factory=list)
    last: float | None = None


class FrameAnalysisStore:
    """Server-memory frame analysis storage, session gates and Vision orchestration."""

    def __init__(
        self,
        *,
        ttl_seconds: float = FRAME_ANALYSIS_TTL_SECONDS,
        max_per_owner: int = MAX_FRAME_ANALYSES_PER_OWNER,
        clock: Callable[[], Any] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        time_clock: Callable[[], float] | None = None,
        frames_per_minute: int = MAX_FRAMES_PER_MINUTE,
        min_interval_seconds: float = MIN_FRAME_INTERVAL_SECONDS,
        session_ttl_seconds: float = FRAME_SESSION_TTL_SECONDS,
        max_sessions_per_owner: int = MAX_FRAME_SESSIONS_PER_OWNER,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        if max_per_owner < 1:
            raise ValueError("max_per_owner must be at least 1")
        if frames_per_minute < 1:
            raise ValueError("frames_per_minute must be at least 1")
        if min_interval_seconds < 0:
            raise ValueError("min_interval_seconds must not be negative")
        if session_ttl_seconds <= 0:
            raise ValueError("session_ttl_seconds must be positive")
        if max_sessions_per_owner < 1:
            raise ValueError("max_sessions_per_owner must be at least 1")
        self._ttl_seconds = float(ttl_seconds)
        self._max_per_owner = max_per_owner
        self._frames_per_minute = frames_per_minute
        self._min_interval_seconds = float(min_interval_seconds)
        self._session_ttl_seconds = float(session_ttl_seconds)
        self._max_sessions_per_owner = max_sessions_per_owner
        self._clock = clock
        self._wall_clock = wall_clock
        self._time_clock = time_clock
        self._records: dict[tuple[UUID, UUID, UUID], FrameAnalysisRecord] = {}
        self._expires: dict[tuple[UUID, UUID, UUID], float] = {}
        self._sessions: dict[tuple[UUID, UUID], _CaptureSessionState] = {}
        self._rates: dict[UUID, _OwnerRateState] = {}

    def _now(self) -> tuple[datetime, float]:
        if self._time_clock is not None:
            wall = (
                self._wall_clock()
                if self._wall_clock is not None
                else datetime.now(UTC)
            )
            if wall.tzinfo is None:
                wall = wall.replace(tzinfo=UTC)
            return wall, float(self._time_clock())
        if self._clock is not None:
            value = self._clock()
            if isinstance(value, datetime):
                wall = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
                return wall, wall.timestamp()
            wall = (
                self._wall_clock()
                if self._wall_clock is not None
                else datetime.now(UTC)
            )
            if wall.tzinfo is None:
                wall = wall.replace(tzinfo=UTC)
            return wall, float(value)
        wall = self._wall_clock() if self._wall_clock is not None else datetime.now(UTC)
        if wall.tzinfo is None:
            wall = wall.replace(tzinfo=UTC)
        return wall, time.monotonic()

    def _purge_expired(self, now_seconds: float) -> None:
        expired = [
            key for key, expiry in self._expires.items() if expiry <= now_seconds
        ]
        for key in expired:
            self._records.pop(key, None)
            self._expires.pop(key, None)

    def _purge_expired_sessions(
        self, owner_id: UUID | None, now_seconds: float
    ) -> None:
        cutoff = now_seconds - self._session_ttl_seconds
        expired = [
            key
            for key, state in self._sessions.items()
            if (owner_id is None or key[0] == owner_id)
            and not state.in_flight
            and state.last_activity <= cutoff
        ]
        for key in expired:
            state = self._sessions.pop(key, None)
            if state is not None and state.task is not None and not state.task.done():
                state.task.cancel()

    def _evict_owner_sessions(self, owner_id: UUID, now_seconds: float) -> None:
        self._purge_expired_sessions(owner_id, now_seconds)
        owner_total = sum(1 for key in self._sessions if key[0] == owner_id)
        if owner_total < self._max_sessions_per_owner:
            return
        idle_keys = sorted(
            (
                key
                for key, state in self._sessions.items()
                if key[0] == owner_id and not state.in_flight
            ),
            key=lambda key: self._sessions[key].last_activity,
        )
        while owner_total >= self._max_sessions_per_owner and idle_keys:
            victim = idle_keys.pop(0)
            state = self._sessions.pop(victim, None)
            owner_total -= 1
            if state is not None and state.task is not None and not state.task.done():
                state.task.cancel()

    def _acquire_session(
        self, owner_id: UUID, capture_session_id: UUID, now_seconds: float
    ) -> _CaptureSessionState:
        key = (owner_id, capture_session_id)
        self._purge_expired_sessions(owner_id, now_seconds)
        state = self._sessions.get(key)
        if state is None:
            self._evict_owner_sessions(owner_id, now_seconds)
            state = _CaptureSessionState(last_activity=now_seconds)
            self._sessions[key] = state
        else:
            state.last_activity = now_seconds
        return state

    def save(
        self,
        owner_id: UUID,
        conversation_id: UUID,
        turn_idempotency_key: UUID,
        *,
        capture_session_id: UUID,
        text: str,
        model: str,
        mime: str = "image/jpeg",
    ) -> FrameAnalysisRecord:
        wall, now_seconds = self._now()
        self._purge_expired(now_seconds)
        key = (owner_id, conversation_id, turn_idempotency_key)
        self._records.pop(key, None)
        self._expires.pop(key, None)
        owner_keys = [item for item in self._records if item[0] == owner_id]
        while len(owner_keys) >= self._max_per_owner:
            oldest = owner_keys.pop(0)
            self._records.pop(oldest, None)
            self._expires.pop(oldest, None)
        record = FrameAnalysisRecord(
            owner_id=owner_id,
            conversation_id=conversation_id,
            turn_idempotency_key=turn_idempotency_key,
            capture_session_id=capture_session_id,
            text=text,
            mime=mime,
            model=model,
            created_at=wall,
            expires_at=wall + timedelta(seconds=self._ttl_seconds),
        )
        self._records[key] = record
        self._expires[key] = now_seconds + self._ttl_seconds
        return record

    def consume_for_turn(
        self,
        owner_id: UUID,
        conversation_id: UUID,
        turn_idempotency_key: UUID | None,
    ) -> tuple[str, str] | None:
        if turn_idempotency_key is None:
            return None
        key = (owner_id, conversation_id, turn_idempotency_key)
        _, now_seconds = self._now()
        self._purge_expired(now_seconds)
        record = self._records.pop(key, None)
        self._expires.pop(key, None)
        if record is None:
            return None
        return record.text, record.mime

    def cancel_session(self, owner_id: UUID, capture_session_id: UUID) -> None:
        _, now_seconds = self._now()
        key = (owner_id, capture_session_id)
        state = self._sessions.get(key)
        if state is None:
            self._purge_expired_sessions(owner_id, now_seconds)
            self._evict_owner_sessions(owner_id, now_seconds)
            state = _CaptureSessionState(last_activity=now_seconds)
            self._sessions[key] = state
        else:
            state.last_activity = now_seconds
        state.cancelled = True
        task = state.task
        if task is not None and not task.done():
            task.cancel()
        self._purge_expired(now_seconds)
        stale = [
            record_key
            for record_key, record in self._records.items()
            if record.owner_id == owner_id
            and record.capture_session_id == capture_session_id
        ]
        for record_key in stale:
            self._records.pop(record_key, None)
            self._expires.pop(record_key, None)

    def close(self) -> None:
        for state in self._sessions.values():
            task = state.task
            if task is not None and not task.done():
                task.cancel()
        self._records.clear()
        self._expires.clear()
        self._sessions.clear()
        self._rates.clear()

    async def aclose(self) -> None:
        self.close()

    async def _watch_disconnect(self, check: Callable[[], Awaitable[bool]]) -> bool:
        try:
            while True:
                if await check():
                    return True
                await asyncio.sleep(0.02)
        except Exception:  # noqa: BLE001 - a broken watcher means no reliable connection.
            return True

    async def _await_provider(
        self,
        provider_task: asyncio.Task[Any],
        is_disconnected: Callable[[], Awaitable[bool]] | None,
    ) -> Any:
        watcher: asyncio.Task[bool] | None = None
        try:
            if is_disconnected is not None:
                if await is_disconnected():
                    provider_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await provider_task
                    raise FrameAnalysisError("client_disconnected", 499)
                watcher = asyncio.create_task(self._watch_disconnect(is_disconnected))
                done, _ = await asyncio.wait(
                    {provider_task, watcher},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if watcher in done and watcher.result():
                    provider_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await provider_task
                    raise FrameAnalysisError("client_disconnected", 499)
            return await provider_task
        finally:
            if watcher is not None:
                watcher.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await watcher
            if not provider_task.done():
                provider_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await provider_task

    async def analyze_frame(
        self,
        app: FastAPI,
        owner_id: UUID,
        *,
        capture_session_id: UUID,
        frame_seq: int,
        source: Literal["camera", "screen"],
        conversation_id: UUID,
        turn_idempotency_key: UUID,
        mime: str,
        image: bytes,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> FrameAnalysisRecord:
        del source  # Accepted metadata only; never sent to the Vision provider.
        if not image:
            raise FrameAnalysisError("invalid_frame", 422)
        if len(image) > MAX_FRAME_BYTES:
            raise FrameAnalysisError("frame_too_large", 413)

        session_key = (owner_id, capture_session_id)
        _, now_seconds = self._now()
        state = self._acquire_session(owner_id, capture_session_id, now_seconds)
        if state.cancelled:
            raise FrameAnalysisError("capture_cancelled", 409)
        if frame_seq <= state.last_frame_seq:
            raise FrameAnalysisError("frame_out_of_order", 409)
        if state.in_flight:
            raise FrameAnalysisError("frame_in_progress", 409)

        target = await resolve_vision_target(app, owner_id)
        if target is None:
            raise FrameAnalysisError("vision_unavailable", 503)
        _, now_seconds = self._now()
        # The session may have been cancelled, expired or evicted while resolving.
        current = self._sessions.get(session_key)
        if current is None:
            self._evict_owner_sessions(owner_id, now_seconds)
            self._sessions[session_key] = state
        elif current is not state:
            state = current
        state.last_activity = now_seconds
        # Re-check session state after the provider resolution await.
        if state.cancelled:
            raise FrameAnalysisError("capture_cancelled", 409)
        if frame_seq <= state.last_frame_seq:
            raise FrameAnalysisError("frame_out_of_order", 409)
        if state.in_flight:
            raise FrameAnalysisError("frame_in_progress", 409)
        rate = self._rates.setdefault(owner_id, _OwnerRateState())
        rate.timestamps = [
            stamp
            for stamp in rate.timestamps
            if now_seconds - stamp < FRAME_RATE_WINDOW_SECONDS
        ]
        if len(rate.timestamps) >= self._frames_per_minute or (
            rate.last is not None
            and now_seconds - rate.last < self._min_interval_seconds
        ):
            raise FrameAnalysisError("frame_rate_limited", 429)

        state.last_frame_seq = frame_seq
        state.in_flight = True
        rate.timestamps.append(now_seconds)
        rate.last = now_seconds

        provider_task: asyncio.Task[Any] | None = None
        try:
            vision_request = VisionRequest(
                model=target.model,
                image=image,
                mime=mime,
                prompt=DEFAULT_VISION_PROMPT,
                request_id=uuid5(
                    NAMESPACE_URL,
                    f"pda:frame:{owner_id}:{capture_session_id}:{frame_seq}",
                ),
            )
            provider_task = asyncio.create_task(target.provider.analyze(vision_request))
            state.task = provider_task
            result = await self._await_provider(provider_task, is_disconnected)
            if state.cancelled:
                raise FrameAnalysisError("capture_cancelled", 409)
            text = clean_text(result.text, DEFAULT_LIMITS.max_extracted_chars)
            if not text.strip():
                raise FrameAnalysisError("vision_failed", 502)
            return self.save(
                owner_id,
                conversation_id,
                turn_idempotency_key,
                capture_session_id=capture_session_id,
                text=text,
                model=target.model,
                mime=mime,
            )
        except FrameAnalysisError:
            raise
        except VisionQueueFullError:
            raise FrameAnalysisError("vision_busy", 503) from None
        except VisionTimeoutError, TimeoutError:
            raise FrameAnalysisError("vision_timeout", 504) from None
        except VisionRateLimitError:
            raise FrameAnalysisError("vision_rate_limited", 429) from None
        except VisionAuthenticationError:
            raise FrameAnalysisError("vision_auth_failed", 502) from None
        except VisionProviderError:
            raise FrameAnalysisError("vision_failed", 502) from None
        except asyncio.CancelledError:
            if state.cancelled:
                raise FrameAnalysisError("capture_cancelled", 409) from None
            raise
        except Exception:  # noqa: BLE001 - never expose provider internals.
            logger.warning(
                "frame_analysis_failed owner_id=%s session_id=%s seq=%s",
                owner_id,
                capture_session_id,
                frame_seq,
            )
            raise FrameAnalysisError("vision_failed", 502) from None
        finally:
            if provider_task is not None:
                if not provider_task.done():
                    provider_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await provider_task
                state.task = None
            state.in_flight = False
            _, finished_at = self._now()
            state.last_activity = finished_at


def decode_frame_image(
    mime: str,
    image_base64: str,
    *,
    max_bytes: int = MAX_FRAME_BYTES,
    max_edge: int = MAX_FRAME_EDGE_PX,
    max_pixels: int = MAX_FRAME_PIXELS,
) -> bytes:
    if not isinstance(image_base64, str) or not image_base64:
        raise FrameAnalysisError("invalid_frame", 422)
    try:
        raw = base64.b64decode(image_base64, validate=True)
    except binascii.Error, ValueError:
        raise FrameAnalysisError("invalid_frame", 422) from None
    if not raw:
        raise FrameAnalysisError("invalid_frame", 422)
    if len(raw) > max_bytes:
        raise FrameAnalysisError("frame_too_large", 413)
    detected = sniff_image(raw)
    if detected is None:
        raise FrameAnalysisError("unsupported_frame_type", 415)
    if detected != mime:
        raise FrameAnalysisError("frame_type_mismatch", 415)
    try:
        width, height = image_dimensions(raw, mime)
    except AttachmentError as exc:
        if exc.code == "unsupported_type":
            raise FrameAnalysisError("unsupported_frame_type", 415) from None
        raise FrameAnalysisError("invalid_frame", 422) from None
    if width > max_edge or height > max_edge:
        raise FrameAnalysisError("frame_dimensions_too_large", 413)
    if width * height > max_pixels:
        raise FrameAnalysisError("frame_too_large", 413)
    return raw


async def read_limited_body(
    request: Request, limit: int = MAX_FRAME_BODY_BYTES
) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            raise FrameAnalysisError("invalid_request", 400) from None
        if declared < 0:
            raise FrameAnalysisError("invalid_request", 400)
        if declared > limit:
            raise FrameAnalysisError("frame_too_large", 413)
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise FrameAnalysisError("frame_too_large", 413)
        chunks.append(chunk)
    return b"".join(chunks)


def parse_frame_input(body: bytes) -> FrameInput:
    try:
        data = json.loads(body)
    except json.JSONDecodeError, UnicodeDecodeError, ValueError:
        raise FrameAnalysisError("invalid_request", 422) from None
    if not isinstance(data, dict):
        raise FrameAnalysisError("invalid_request", 422)
    try:
        return FrameInput.model_validate(data)
    except ValidationError:
        raise FrameAnalysisError("invalid_request", 422) from None


def _frame_store(app: FastAPI) -> FrameAnalysisStore:
    store = getattr(app.state, "frame_analysis", None)
    if store is None:
        store = FrameAnalysisStore()
        app.state.frame_analysis = store
    return store


def install_frames(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    @app.exception_handler(FrameAnalysisError)
    async def frame_analysis_error(
        request: Request, exc: FrameAnalysisError
    ) -> Response:
        key = f"frames.{exc.code}"
        message = translate_server_message(key, current_locale(request.app))
        if message == key:
            message = exc.message
        error_response = getattr(request.app.state, "error_response", None)
        if callable(error_response):
            response = error_response(request, exc.status, exc.code, message)
            if isinstance(response, Response):
                return response
        return JSONResponse(
            {
                "code": exc.code,
                "message": message,
                "trace_id": str(getattr(request.state, "trace_id", "")),
            },
            status_code=exc.status,
        )

    @app.get("/api/v1/vision/capabilities")
    async def vision_capabilities(
        request: Request,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> Response:
        target = await resolve_vision_target(request.app, owner_id)
        body = VisionCapabilitiesView(available=target is not None)
        return JSONResponse(
            body.model_dump(mode="json"),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/v1/vision/frames")
    async def analyze_frame(
        request: Request,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> Response:
        body = await read_limited_body(request)
        frame = parse_frame_input(body)
        image = decode_frame_image(frame.mime, frame.image_base64)
        record = await _frame_store(request.app).analyze_frame(
            request.app,
            owner_id,
            capture_session_id=frame.capture_session_id,
            frame_seq=frame.frame_seq,
            source=frame.source,
            conversation_id=frame.conversation_id,
            turn_idempotency_key=frame.turn_idempotency_key,
            mime=frame.mime,
            image=image,
            is_disconnected=request.is_disconnected,
        )
        view = FrameAnalysisView(
            analysis_id=record.analysis_id,
            model=record.model,
            expires_at=record.expires_at,
        )
        return JSONResponse(
            view.model_dump(mode="json"),
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/api/v1/vision/frames/sessions/{capture_session_id}", status_code=204)
    async def cancel_capture_session(
        request: Request,
        capture_session_id: UUID,
        owner_id: Annotated[UUID, Depends(authorize)],
    ) -> Response:
        _frame_store(request.app).cancel_session(owner_id, capture_session_id)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
