import asyncio
import inspect
import json
import logging
import traceback
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID, uuid4

from fastapi import (
    Depends,
    FastAPI,
    Header,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.exceptions import HTTPException

from pda_agent_runtime.main_agent import render_worker_turn_metrics
from pda_api.attachments import install_attachments, localized_attachment_message
from pda_api.auth import (
    CONNECTION_DB_RECHECK_SECONDS,
    CONNECTION_REPROOF_HTM,
    CONNECTION_REPROOF_PATH,
    parse_reproof_frame,
)
from pda_api.character_activation import CharacterActivationService
from pda_api.emergency import emergency_banner_from_app, emergency_view_from_app
from pda_api.frames import (
    FrameAnalysisError,
    FrameAnalysisStore,
    install_frames,
)
from pda_api.knowledge import EmbeddingProviderResolver, install_knowledge
from pda_api.logging_middleware import render_http_metrics
from pda_api.provider_service import ProviderAPISettings, ProviderService
from pda_api.realtime import (
    StreamSessionTracker,
    owner_events_from,
    parse_last_event_id,
    sse_event_id,
)
from pda_api.runtime_info import install_runtime_info
from pda_api.server_locale import current_locale, install_server_locale
from pda_api.speech_output import SpeechOutputService, SpeechSubscription
from pda_api.voice import VoiceSessionRegistry
from pda_attachments import (
    ATTACHMENT_ERROR_MESSAGES,
    DEFAULT_LIMITS,
    AttachmentError,
)
from pda_decision_providers.metrics import process_decision_metrics
from pda_emotion import (
    EmotionEngine,
    EmotionEventRecord,
    EmotionSnapshot,
    EmotionState,
    ExpressionPlan,
    InMemoryEmotionStore,
    RelationshipState,
)
from pda_logging import emit
from pda_logging.context import get_trace_dict
from pda_logging.metrics import render_metrics as render_observability_metrics
from pda_logging.redaction import classify_exception, sanitize_traceback_text
from pda_memory.hybrid import HybridSearchEngine
from pda_memory.knowledge import KnowledgeIndexingService
from pda_persistence.auth import AuthUnavailable
from pda_persistence.chat import (
    AttachmentGone,
    AttachmentStorageUnavailable,
    ChatCapacity,
    ChatConflict,
    ChatDiagnostics,
    ChatEvent,
    ChatMissing,
    ChatRepository,
    ChatUnavailable,
    Conversation,
    Message,
    Turn,
    WorkerReadiness,
    WorkerStatus,
)
from pda_persistence.context_capture import (
    ContextCaptureConflict,
    ContextCaptureInvalid,
    ContextCaptureMissing,
    ContextCaptureUnavailable,
)
from pda_persistence.emotion import EmotionUnavailable
from pda_persistence.env_config import DEFAULT_TIMEZONE
from pda_persistence.ephemeral import EphemeralStatus
from pda_persistence.i18n import translate_server_message
from pda_persistence.providers import ProviderUnavailable
from pda_persistence.realtime import OwnerEvent, merge_realtime_events
from pda_persistence.retention import (
    CONTROLLABLE_DELETION_SCOPE,
    InMemoryRetentionStore,
    RetentionConflict,
    RetentionPolicy,
    RetentionService,
    RetentionUnavailable,
)
from pda_persistence.server_timezone import ServerTimezoneResolver
from pda_providers.request_queues import render_request_queue_metrics
from pda_scheduler import JobState
from pda_security.audit_bridge import (
    ConfigAuditBridge,
    emit_audit_write_failed,
    normalize_trace_id,
)

type Authorize = Callable[[Request], Awaitable[UUID]]
type ReadinessWorker = WorkerReadiness | Literal["unknown"]
type ReadinessMode = Literal["normal", "degraded", "unavailable"]
type DependencyStatus = Literal["ok", "unavailable"]
type WakeupStatus = Literal["ok", "unavailable", "unconfigured"]

logger = logging.getLogger(__name__)

_UNKNOWN_SLOT_REASONS: frozenset[str] = frozenset(
    {
        "timeout",
        "stream_aborted",
        "partial_failure",
        "incomplete_stream",
        "consumer_cancelled",
        "provider_error",
        "mismatched_event",
        "unconfirmed_after_restart",
        "owner_process_dead",
        "unknown",
    }
)


def _bounded_unknown_slot_reason(reason: str | None) -> str:
    if isinstance(reason, str) and reason in _UNKNOWN_SLOT_REASONS:
        return reason
    return "unknown"


class Liveness(TypedDict):
    status: Literal["ok"]


class Readiness(BaseModel):
    status: Literal["ok", "not_ready"]
    mode: ReadinessMode
    database: DependencyStatus
    worker: ReadinessWorker
    emergency_banner: Literal["emergency", "read_only"] | None = None


def _readiness_payload(app: FastAPI, body: Readiness) -> dict[str, Any]:
    payload = body.model_dump(mode="json")
    if getattr(app.state, "emergency_coordinator", None) is None:
        payload.pop("emergency_banner", None)
    else:
        payload["emergency_banner"] = emergency_banner_from_app(app)
    return payload


class WorkerDiagnostics(BaseModel):
    status: WorkerStatus | None
    ready: bool
    readiness_state: WorkerReadiness
    heartbeat_age_seconds: float | None


class SlotDiagnostics(BaseModel):
    provider_id: UUID
    lifecycle_state: Literal["idle", "active", "unknown", "uninitialized"]
    request_id: UUID | None
    owner_epoch: int
    unknown_reason: str | None


class JobCounts(BaseModel):
    queued: int = 0
    running: int = 0
    succeeded: int = 0
    failed: int = 0
    cancelled: int = 0


class SchedulerJobCounts(BaseModel):
    queued: int = 0
    running: int = 0
    paused: int = 0
    retry_wait: int = 0
    cancel_pending: int = 0
    cancelled: int = 0
    succeeded: int = 0
    failed: int = 0
    dead_letter: int = 0


class OpsDiagnostics(BaseModel):
    mode: Literal["normal", "degraded"]
    database: Literal["ok"]
    redis_wakeup: WakeupStatus
    worker: WorkerDiagnostics
    jobs: JobCounts
    slots: list[SlotDiagnostics]
    scheduler: SchedulerJobCounts | None = None
    unknown_slot_reasons: dict[str, int] | None = None


class Error(BaseModel):
    code: str
    message: str
    trace_id: UUID


class TurnInput(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]
    speech: bool = True
    mode: Literal["normal", "sfw"] = "normal"
    attachment_ids: list[UUID] = Field(default_factory=list)


class SpeechOutputInput(BaseModel):
    enabled: bool = True


class ConversationPage(BaseModel):
    items: list[Conversation]
    next_cursor: int | None = None


class MessagePage(BaseModel):
    items: list[Message]
    next_cursor: int | None


class EventPage(BaseModel):
    items: list[ChatEvent | OwnerEvent]
    next_cursor: int | None
    next_owner_cursor: int | None = None


class EphemeralStartInput(BaseModel):
    recall_existing_memories: bool = True


class EphemeralRecallInput(BaseModel):
    recall_existing_memories: bool


class RetentionInput(BaseModel):
    expected_version: int = Field(ge=0)
    retention_days: int = Field(ge=1, le=3650)
    archive_days: int | None = Field(default=None, ge=1, le=3650)


class RetentionView(BaseModel):
    owner_id: UUID
    retention_days: int
    archive_days: int | None
    version: int
    updated_at: datetime | None
    controllable_deletion_scope: list[str]
    external_retention_note: str
    backup_delay_note: str


class ExpressionSetting(BaseModel):
    expression_intensity: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)


class EmotionStateView(BaseModel):
    persona_id: UUID
    emotion: EmotionState
    relationship: RelationshipState
    expression: ExpressionPlan
    expression_intensity: float
    version: int
    updated_at: datetime


class EmotionEventPage(BaseModel):
    items: list[EmotionEventRecord]


def _emotion_state_view(
    snapshot: EmotionSnapshot, expression_intensity: float
) -> EmotionStateView:
    return EmotionStateView(
        persona_id=snapshot.persona_id,
        emotion=snapshot.emotion,
        relationship=snapshot.relationship,
        expression=snapshot.expression,
        expression_intensity=expression_intensity,
        version=snapshot.version,
        updated_at=snapshot.updated_at,
    )


async def _deny(_request: Request) -> UUID:
    raise HTTPException(401)


def _format_metrics(snapshot: OpsDiagnostics) -> str:
    lines = [
        "# HELP pda_worker_ready Whether the agent worker heartbeat is ready and fresh.",
        "# TYPE pda_worker_ready gauge",
        f"pda_worker_ready {1 if snapshot.worker.ready else 0}",
    ]
    if snapshot.worker.heartbeat_age_seconds is not None:
        lines.extend(
            [
                "# HELP pda_worker_heartbeat_age_seconds Age of the latest agent worker heartbeat in seconds.",
                "# TYPE pda_worker_heartbeat_age_seconds gauge",
                f"pda_worker_heartbeat_age_seconds {snapshot.worker.heartbeat_age_seconds}",
            ]
        )
    lines.extend(
        [
            "# HELP pda_redis_wakeup_reachable Whether Redis wakeup coordination is reachable.",
            "# TYPE pda_redis_wakeup_reachable gauge",
            f"pda_redis_wakeup_reachable {1 if snapshot.redis_wakeup == 'ok' else 0}",
            "# HELP pda_chat_jobs Current chat jobs by state.",
            "# TYPE pda_chat_jobs gauge",
            f'pda_chat_jobs{{state="queued"}} {snapshot.jobs.queued}',
            f'pda_chat_jobs{{state="running"}} {snapshot.jobs.running}',
            f'pda_chat_jobs{{state="succeeded"}} {snapshot.jobs.succeeded}',
            f'pda_chat_jobs{{state="failed"}} {snapshot.jobs.failed}',
            f'pda_chat_jobs{{state="cancelled"}} {snapshot.jobs.cancelled}',
        ]
    )
    if snapshot.scheduler is not None:
        scheduler = snapshot.scheduler
        lines.extend(
            [
                "# HELP pda_scheduler_jobs Current durable scheduler jobs by state.",
                "# TYPE pda_scheduler_jobs gauge",
                f'pda_scheduler_jobs{{state="queued"}} {scheduler.queued}',
                f'pda_scheduler_jobs{{state="running"}} {scheduler.running}',
                f'pda_scheduler_jobs{{state="paused"}} {scheduler.paused}',
                f'pda_scheduler_jobs{{state="retry_wait"}} {scheduler.retry_wait}',
                f'pda_scheduler_jobs{{state="cancel_pending"}} {scheduler.cancel_pending}',
                f'pda_scheduler_jobs{{state="cancelled"}} {scheduler.cancelled}',
                f'pda_scheduler_jobs{{state="succeeded"}} {scheduler.succeeded}',
                f'pda_scheduler_jobs{{state="failed"}} {scheduler.failed}',
                f'pda_scheduler_jobs{{state="dead_letter"}} {scheduler.dead_letter}',
            ]
        )
    return (
        "\n".join(lines) + "\n" + render_http_metrics() + render_worker_turn_metrics()
    )


def _emergency_metrics(app: FastAPI) -> str:
    """Render bounded emergency-mode gauges independent of Grafana (#41)."""

    view = emergency_view_from_app(app)
    lines = [
        "# HELP pda_emergency_mode Current emergency mode (one series set to 1).",
        "# TYPE pda_emergency_mode gauge",
        f'pda_emergency_mode{{mode="{view.mode}"}} 1',
        "# HELP pda_emergency_writable Whether normal-mode writes are allowed.",
        "# TYPE pda_emergency_writable gauge",
        f"pda_emergency_writable {1 if view.writable else 0}",
        "# HELP pda_emergency_journal_available Whether the emergency journal is available.",
        "# TYPE pda_emergency_journal_available gauge",
        f"pda_emergency_journal_available {1 if view.journal_available else 0}",
        "# HELP pda_emergency_journal_sequence Latest emergency journal sequence.",
        "# TYPE pda_emergency_journal_sequence gauge",
        f"pda_emergency_journal_sequence {view.journal_sequence}",
        "# HELP pda_emergency_snapshot_version Emergency snapshot version.",
        "# TYPE pda_emergency_snapshot_version gauge",
        f"pda_emergency_snapshot_version {view.snapshot_version}",
    ]
    if view.snapshot_at is not None:
        age = max(0.0, (datetime.now(UTC) - view.snapshot_at).total_seconds())
        lines.extend(
            [
                "# HELP pda_emergency_snapshot_age_seconds Age of the emergency snapshot in seconds.",
                "# TYPE pda_emergency_snapshot_age_seconds gauge",
                f"pda_emergency_snapshot_age_seconds {age}",
            ]
        )
    if view.replay is not None:
        lines.extend(
            [
                "# HELP pda_emergency_replay_conflicts Emergency replay conflict count.",
                "# TYPE pda_emergency_replay_conflicts gauge",
                f"pda_emergency_replay_conflicts {view.replay.conflict_count}",
                "# HELP pda_emergency_replay_unknown_effects Emergency replay unknown effect count.",
                "# TYPE pda_emergency_replay_unknown_effects gauge",
                f"pda_emergency_replay_unknown_effects {view.replay.unknown_effect_count}",
            ]
        )
    return "\n".join(lines) + "\n"


def _accepts_keyword(function: Any, name: str) -> bool:
    try:
        parameters = inspect.signature(function).parameters
    except TypeError, ValueError:
        return False
    return name in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _reproof_challenge_frame(auth: Any, challenge: str) -> dict[str, Any]:
    expires_in = int(auth.settings.challenge_seconds)
    htu = f"{auth.settings.origin}{CONNECTION_REPROOF_PATH}"
    payload = {
        "challenge": challenge,
        "expires_in": expires_in,
        "htm": CONNECTION_REPROOF_HTM,
        "htu": htu,
    }
    return {
        "type": "auth.reproof",
        "challenge": challenge,
        "expires_in": expires_in,
        "htm": CONNECTION_REPROOF_HTM,
        "htu": htu,
        "payload": payload,
    }


def _reproof_timeout(auth: Any) -> float:
    return float(
        min(
            int(auth.settings.challenge_seconds),
            int(auth.settings.connection_reproof_seconds),
        )
    )


def _conversation_event_seq(payload: dict[str, Any]) -> int:
    try:
        return int(payload.get("event_seq", 0))
    except TypeError, ValueError:
        return 0


def _log_readiness_transition(
    app: FastAPI,
    *,
    mode: ReadinessMode,
    worker_state: WorkerReadiness | Literal["unknown"],
    worker_status: WorkerStatus | None = None,
    heartbeat_age_seconds: float | None = None,
    redis_wakeup: WakeupStatus | None = None,
    unknown_slots: tuple[str, ...] = (),
) -> None:
    key = (mode, worker_state, unknown_slots)
    if getattr(app.state, "readiness_log_key", None) == key:
        return
    app.state.readiness_log_key = key
    outcome = "ok" if mode == "normal" else mode
    fields: dict[str, Any] = {"mode": mode, "worker_state": worker_state}
    if worker_status is not None:
        fields["worker_status"] = worker_status
    if heartbeat_age_seconds is not None:
        fields["heartbeat_age_seconds"] = heartbeat_age_seconds
    if redis_wakeup is not None:
        fields["redis_wakeup"] = redis_wakeup
    if unknown_slots:
        fields["unknown_slots"] = list(unknown_slots)
    emitted = emit(
        "server",
        "server.readiness",
        level="info" if mode == "normal" else "warning",
        message="",
        outcome=outcome,
        fields=fields,
    )
    if emitted:
        return
    # Fallback for embeddings/tests without an active pda_logging runtime.
    if mode == "normal":
        logger.info("server_ready mode=normal worker=%s", worker_state)
        return
    if mode == "unavailable":
        logger.warning(
            "server_unavailable mode=unavailable worker_state=%s", worker_state
        )
        return
    logger.warning(
        "server_degraded mode=%s worker_state=%s worker_status=%s "
        "heartbeat_age_seconds=%s redis_wakeup=%s unknown_slots=%s",
        mode,
        worker_state,
        worker_status or "none",
        heartbeat_age_seconds,
        redis_wakeup or "unknown",
        ",".join(unknown_slots) or "none",
    )


def create_app(
    *,
    authorize: Authorize | None = None,
    origin: str | None = None,
    knowledge_service: KnowledgeIndexingService | None = None,
    hybrid_search: HybridSearchEngine | None = None,
    embedding_provider_resolver: EmbeddingProviderResolver | None = None,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    models_path: Path | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan_with_speech(target: FastAPI) -> AsyncGenerator[None]:
        try:
            if lifespan is None:
                yield
            else:
                async with lifespan(target):
                    yield
        finally:
            service = getattr(target.state, "speech_output", None)
            if isinstance(service, SpeechOutputService):
                await service.shutdown()
            frames = getattr(target.state, "frame_analysis", None)
            if frames is not None:
                frames.close()

    app = FastAPI(
        title="PDA API",
        version="1.0.0",
        openapi_url="/api/v1/openapi.json",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan_with_speech,
        responses={
            status: {"model": Error} for status in (401, 403, 404, 409, 422, 429, 503)
        },
    )
    speech_output = SpeechOutputService(app)
    app.state.speech_output = speech_output
    app.state.origin = origin
    app.state.models_path = models_path
    app.state.voice_sessions = VoiceSessionRegistry()
    app.state.character_activation_service = CharacterActivationService(app=app)
    app.state.frame_analysis = FrameAnalysisStore()
    app.state.knowledge_service = knowledge_service
    app.state.hybrid_search = hybrid_search
    app.state.embedding_provider_resolver = embedding_provider_resolver
    app.state.job_repository = None
    app.state.job_scheduler = None
    app.state.job_owner_id = None

    @app.middleware("http")
    async def request_context(request: Request, call_next: Any) -> Response:
        request.state.trace_id = uuid4()
        response = await call_next(request)
        path = request.url.path
        if response.status_code >= 500:
            logger.error(
                "request_failed trace_id=%s method=%s status=%s",
                request.state.trace_id,
                request.method,
                response.status_code,
            )
        if (
            path.startswith(("/api/", "/health/"))
            or path == "/sw.js"
            or "Cache-Control" not in response.headers
        ):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Trace-Id"] = str(request.state.trace_id)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data:; "
            "connect-src 'self'; worker-src 'self' blob:; frame-src 'self'; "
            "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
        )
        return response

    def error(
        request: Request,
        status: int,
        code: str,
        message: str,
        *,
        reason: str | None = None,
    ) -> Response:
        payload = Error(
            code=code,
            message=message,
            trace_id=request.state.trace_id,
        ).model_dump(mode="json")
        if reason is not None:
            payload["reason"] = reason
        return JSONResponse(payload, status_code=status)

    app.state.error_response = error

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, _exc: RequestValidationError) -> Response:
        return error(
            request,
            422,
            "invalid_request",
            translate_server_message("api.invalid_request", current_locale(request.app)),
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        locale = current_locale(request.app)
        code, key = {
            401: ("auth_required", "api.auth_required"),
            403: ("origin_denied", "api.origin_denied"),
            404: ("not_found", "api.not_found"),
            422: ("invalid_request", "api.invalid_request"),
        }.get(exc.status_code, ("request_error", "api.request_error"))
        response = error(
            request,
            exc.status_code,
            code,
            translate_server_message(key, locale),
        )
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(ChatMissing)
    async def missing(request: Request, _exc: ChatMissing) -> Response:
        return error(
            request,
            404,
            "not_found",
            translate_server_message("api.not_found", current_locale(request.app)),
        )

    @app.exception_handler(ChatConflict)
    async def conflict(request: Request, exc: ChatConflict) -> Response:
        locale = current_locale(request.app)
        code = str(exc) or "idempotency_conflict"
        if code in ATTACHMENT_ERROR_MESSAGES:
            message = localized_attachment_message(request.app, code)
        elif code == "idempotency_conflict":
            message = translate_server_message("chat.idempotency_conflict", locale)
        else:
            message = translate_server_message("chat.conflict_state", locale)
        return error(request, 409, code, message)

    @app.exception_handler(AttachmentError)
    async def attachment_error(request: Request, exc: AttachmentError) -> Response:
        message = localized_attachment_message(request.app, exc.code)
        return error(request, exc.status, exc.code, message)

    @app.exception_handler(FrameAnalysisError)
    async def frame_analysis_error(
        request: Request, exc: FrameAnalysisError
    ) -> Response:
        return error(request, exc.status, exc.code, exc.message)

    @app.exception_handler(AttachmentGone)
    async def attachment_gone(request: Request, _exc: AttachmentGone) -> Response:
        return error(
            request,
            410,
            "attachment_unavailable",
            localized_attachment_message(request.app, "attachment_unavailable"),
        )

    @app.exception_handler(AttachmentStorageUnavailable)
    async def attachment_storage_unavailable(
        request: Request, exc: AttachmentStorageUnavailable
    ) -> Response:
        logger.error(
            "attachment_storage_unavailable trace_id=%s exception_class=%s",
            request.state.trace_id,
            type(exc).__name__,
        )
        return error(
            request,
            503,
            "storage_unavailable",
            translate_server_message(
                "file_storage.unreachable", current_locale(request.app)
            ),
        )

    @app.exception_handler(RetentionConflict)
    async def retention_conflict(request: Request, _exc: RetentionConflict) -> Response:
        return error(
            request,
            409,
            "retention_version_conflict",
            translate_server_message(
                "retention.version_conflict", current_locale(request.app)
            ),
        )

    @app.exception_handler(RetentionUnavailable)
    async def retention_unavailable(
        request: Request, exc: RetentionUnavailable
    ) -> Response:
        exception_class, reason = classify_exception(exc)
        logger.error(
            "retention_storage_unavailable trace_id=%s exception_class=%s "
            "reason=%s traceback=%s",
            request.state.trace_id,
            exception_class,
            reason,
            sanitize_traceback_text("".join(traceback.format_exception(exc))),
        )
        return error(
            request,
            503,
            "storage_unavailable",
            translate_server_message(
                "retention.storage_unavailable", current_locale(request.app)
            ),
        )

    @app.exception_handler(ChatCapacity)
    async def capacity(request: Request, _exc: ChatCapacity) -> Response:
        return error(
            request,
            429,
            "queue_full",
            translate_server_message("api.queue_full", current_locale(request.app)),
        )

    @app.exception_handler(ChatUnavailable)
    async def unavailable(request: Request, exc: ChatUnavailable) -> Response:
        exception_class, reason = classify_exception(exc)
        logger.error(
            "chat_storage_unavailable trace_id=%s exception_class=%s "
            "reason=%s traceback=%s",
            request.state.trace_id,
            exception_class,
            reason,
            sanitize_traceback_text("".join(traceback.format_exception(exc))),
        )
        return error(
            request,
            503,
            "storage_unavailable",
            translate_server_message(
                "api.chat_storage_unavailable", current_locale(request.app)
            ),
        )

    @app.exception_handler(EmotionUnavailable)
    async def emotion_unavailable(
        request: Request, exc: EmotionUnavailable
    ) -> Response:
        exception_class, reason = classify_exception(exc)
        logger.error(
            "emotion_storage_unavailable trace_id=%s exception_class=%s "
            "reason=%s traceback=%s",
            request.state.trace_id,
            exception_class,
            reason,
            sanitize_traceback_text("".join(traceback.format_exception(exc))),
        )
        return error(
            request,
            503,
            "storage_unavailable",
            translate_server_message(
                "emotion.storage_unavailable", current_locale(request.app)
            ),
        )

    @app.exception_handler(ContextCaptureMissing)
    async def context_capture_missing(
        request: Request, _exc: ContextCaptureMissing
    ) -> Response:
        return error(
            request,
            404,
            "not_found",
            translate_server_message("api.not_found", current_locale(request.app)),
        )

    @app.exception_handler(ContextCaptureConflict)
    async def context_capture_conflict(
        request: Request, _exc: ContextCaptureConflict
    ) -> Response:
        return error(
            request,
            409,
            "context_capture_version_conflict",
            translate_server_message(
                "api.context_capture_conflict", current_locale(request.app)
            ),
        )

    @app.exception_handler(ContextCaptureInvalid)
    async def context_capture_invalid(
        request: Request, _exc: ContextCaptureInvalid
    ) -> Response:
        return error(
            request,
            422,
            "invalid_request",
            translate_server_message("api.invalid_request", current_locale(request.app)),
        )

    @app.exception_handler(ContextCaptureUnavailable)
    async def context_capture_unavailable(
        request: Request, exc: ContextCaptureUnavailable
    ) -> Response:
        logger.error(
            "context_capture_storage_unavailable trace_id=%s reason=%s",
            request.state.trace_id,
            exc.reason,
        )
        return error(
            request,
            503,
            "storage_unavailable",
            translate_server_message(
                "api.context_capture_storage_unavailable",
                current_locale(request.app),
            ),
            reason=exc.reason,
        )

    async def owner(request: Request) -> UUID:
        owner_id = await authenticate(request)
        if request.method != "GET" and (
            origin is None or request.headers.get("origin") != origin
        ):
            raise HTTPException(403)
        return owner_id

    async def authenticate(request: Request, *, revalidate: bool = False) -> UUID:
        if authorize is not None:
            return await authorize(request)
        auth = getattr(app.state, "auth", None)
        if auth is None:
            return await _deny(request)
        return await auth.authorize(request, revalidate=revalidate)

    def repository(request: Request) -> ChatRepository:
        store = getattr(request.app.state, "chat", None)
        if store is None:
            raise ChatUnavailable
        return store

    def ephemeral_store(request: Request) -> Any:
        store = repository(request)
        if not hasattr(store, "ephemeral_status"):
            return None
        return store

    def retention_service(request: Request) -> RetentionService:
        store = getattr(request.app.state, "retention", None)
        if isinstance(store, RetentionService):
            return store
        if store is None:
            store = InMemoryRetentionStore()
            request.app.state.retention = store
        repository = getattr(request.app.state, "chat", None)
        return RetentionService(store, repository)

    def retention_view(policy: RetentionPolicy, locale: str) -> RetentionView:
        return RetentionView(
            owner_id=policy.owner_id,
            retention_days=policy.retention_days,
            archive_days=policy.archive_days,
            version=policy.version,
            updated_at=policy.updated_at,
            controllable_deletion_scope=list(CONTROLLABLE_DELETION_SCOPE),
            external_retention_note=translate_server_message(
                "retention.external_provider_note", locale
            ),
            backup_delay_note=translate_server_message(
                "retention.backup_delay_note", locale
            ),
        )

    def config_audit_bridge(app_instance: FastAPI) -> ConfigAuditBridge:
        bridge = getattr(app_instance.state, "config_audit_bridge", None)
        if isinstance(bridge, ConfigAuditBridge):
            return bridge
        bridge = ConfigAuditBridge()
        app_instance.state.config_audit_bridge = bridge
        return bridge

    def record_expression_config_audit(
        request: Request,
        owner_id: UUID,
        *,
        changed_fields: list[str],
        outcome: str,
        reason: str | None = None,
    ) -> None:
        try:
            config_audit_bridge(request.app).record_change(
                action="expression_setting_update",
                actor_scope=f"owner:{owner_id}",
                object_ref="config:expression",
                changed_fields=changed_fields,
                previous_version=None,
                new_version=None,
                outcome=outcome,
                reason=reason,
                trace_id=normalize_trace_id(getattr(request.state, "trace_id", None)),
                request_id=normalize_trace_id(
                    getattr(request.state, "request_id", None)
                ),
            )
        except Exception:  # noqa: BLE001 - audit failure must not break settings
            emit_audit_write_failed(
                domain="config",
                action="expression_setting_update",
                denied=False,
            )

    from pda_api.availability import install_availability
    from pda_api.backup import install_backup
    from pda_api.character_speech import install_character_speech
    from pda_api.characters import install_characters
    from pda_api.diagnostics import install_diagnostics
    from pda_api.emergency import install_emergency
    from pda_api.integrations import install_integrations
    from pda_api.jobs import install_jobs
    from pda_api.mail import install_mail
    from pda_api.memories import install_memories
    from pda_api.notification_channels import install_notification_channels
    from pda_api.notifications import install_notifications
    from pda_api.operations import install_operations
    from pda_api.personality import install_personality
    from pda_api.proactive import install_proactive
    from pda_api.server_timezone import install_server_timezone

    install_attachments(app, owner)
    install_frames(app, owner)
    install_characters(app, owner)
    install_character_speech(app, owner)
    install_memories(app, owner)
    install_knowledge(app, owner)
    install_personality(app, owner)
    install_notifications(app, owner)
    install_proactive(app, owner)
    install_mail(app, owner)
    install_notification_channels(app, owner)
    install_integrations(app, owner)
    install_jobs(app, owner)
    install_diagnostics(app, owner)
    install_server_timezone(app, owner)
    install_server_locale(app, owner)
    install_runtime_info(app, owner)
    install_operations(app, owner)
    install_availability(app, owner)
    install_emergency(app, owner)
    install_backup(app, owner)

    def diagnostics_store(request: Request) -> ChatDiagnostics:
        store = getattr(request.app.state, "diagnostics", None)
        if store is None:
            raise ChatUnavailable
        return store

    def emotion_service(request: Request) -> EmotionEngine:
        service = getattr(request.app.state, "emotion", None)
        if service is None:
            service = EmotionEngine(InMemoryEmotionStore())
            request.app.state.emotion = service
        return service

    async def collect_slot_diagnostics(
        request: Request, owner_id: UUID
    ) -> list[SlotDiagnostics]:
        store = getattr(request.app.state, "providers_store", None)
        settings = getattr(request.app.state, "providers_settings", None)
        if store is None or not isinstance(settings, ProviderAPISettings):
            return []
        service = ProviderService(store, settings=settings)
        try:
            slots = await service.inspect_llm_slots(owner_id)
        except ProviderUnavailable:
            return []
        return [
            SlotDiagnostics(
                provider_id=slot.provider_id,
                lifecycle_state=slot.lifecycle_state,
                request_id=slot.request_id,
                owner_epoch=slot.owner_epoch,
                unknown_reason=slot.unknown_reason,
            )
            for slot in slots
        ]

    async def collect_diagnostics(request: Request, owner_id: UUID) -> OpsDiagnostics:
        store = diagnostics_store(request)
        health = await store.worker_health()
        counts = await store.job_counts(owner_id)
        slots = await collect_slot_diagnostics(request, owner_id)
        wakeup = getattr(request.app.state, "wakeup", None)
        redis_wakeup: WakeupStatus = (
            "unconfigured"
            if wakeup is None
            else "ok"
            if await wakeup.reachable()
            else "unavailable"
        )
        mode: Literal["normal", "degraded"] = "normal" if health.ready else "degraded"
        unknown_slots = tuple(
            f"{slot.provider_id}:{slot.unknown_reason or 'unknown'}"
            for slot in slots
            if slot.lifecycle_state == "unknown"
        )
        scheduler = getattr(request.app.state, "job_scheduler", None)
        scheduler_counts: SchedulerJobCounts | None = None
        if scheduler is not None:
            raw_counts = await asyncio.to_thread(scheduler.counts)
            scheduler_counts = SchedulerJobCounts(
                queued=raw_counts.get(JobState.QUEUED, 0),
                running=raw_counts.get(JobState.RUNNING, 0),
                paused=raw_counts.get(JobState.PAUSED, 0),
                retry_wait=raw_counts.get(JobState.RETRY_WAIT, 0),
                cancel_pending=raw_counts.get(JobState.CANCEL_PENDING, 0),
                cancelled=raw_counts.get(JobState.CANCELLED, 0),
                succeeded=raw_counts.get(JobState.SUCCEEDED, 0),
                failed=raw_counts.get(JobState.FAILED, 0),
                dead_letter=raw_counts.get(JobState.DEAD_LETTER, 0),
            )
        _log_readiness_transition(
            request.app,
            mode=mode,
            worker_state=health.readiness_state,
            worker_status=health.status,
            heartbeat_age_seconds=health.heartbeat_age_seconds,
            redis_wakeup=redis_wakeup,
            unknown_slots=unknown_slots,
        )
        unknown_reason_counts: dict[str, int] = {}
        for slot in slots:
            if slot.lifecycle_state != "unknown":
                continue
            reason = _bounded_unknown_slot_reason(slot.unknown_reason)
            unknown_reason_counts[reason] = unknown_reason_counts.get(reason, 0) + 1
        return OpsDiagnostics(
            mode=mode,
            database="ok",
            redis_wakeup=redis_wakeup,
            worker=WorkerDiagnostics(
                status=health.status,
                ready=health.ready,
                readiness_state=health.readiness_state,
                heartbeat_age_seconds=health.heartbeat_age_seconds,
            ),
            jobs=JobCounts(**counts),
            slots=slots,
            scheduler=scheduler_counts,
            unknown_slot_reasons=unknown_reason_counts or None,
        )

    Owner = Annotated[UUID, Depends(owner)]

    @app.get("/api/v1/voice/capabilities")
    async def voice_capabilities(owner_id: Owner) -> dict[str, Any]:
        from pda_api.voice_providers import speech_capabilities

        try:
            return await speech_capabilities(app, owner_id)
        except ProviderUnavailable:
            raise HTTPException(503) from None

    @app.get("/health/live")
    async def liveness() -> Liveness:
        return {"status": "ok"}

    @app.get(
        "/health/ready",
        response_model=Readiness,
        responses={200: {"model": Readiness}, 503: {"model": Readiness}},
    )
    async def readiness(request: Request) -> Response:
        try:
            health = await diagnostics_store(request).worker_health()
        except ChatUnavailable:
            _log_readiness_transition(
                request.app, mode="unavailable", worker_state="unknown"
            )
            body = Readiness(
                status="not_ready",
                mode="unavailable",
                database="unavailable",
                worker="unknown",
            )
            return JSONResponse(_readiness_payload(request.app, body), status_code=503)
        worker_state = health.readiness_state
        _log_readiness_transition(
            request.app,
            mode="normal" if health.ready else "degraded",
            worker_state=worker_state,
            worker_status=health.status,
            heartbeat_age_seconds=health.heartbeat_age_seconds,
        )
        if health.ready:
            body = Readiness(status="ok", mode="normal", database="ok", worker="ready")
            return JSONResponse(_readiness_payload(request.app, body), status_code=200)
        body = Readiness(
            status="not_ready",
            mode="degraded",
            database="ok",
            worker=worker_state,
        )
        return JSONResponse(_readiness_payload(request.app, body), status_code=503)

    @app.get("/api/v1/ops/diagnostics", response_model_exclude_none=True)
    async def ops_diagnostics(request: Request, owner_id: Owner) -> OpsDiagnostics:
        return await collect_diagnostics(request, owner_id)

    @app.get("/api/v1/emotion/state")
    async def emotion_state(request: Request, owner_id: Owner) -> EmotionStateView:
        service = emotion_service(request)
        snapshot = await service.snapshot_for_owner(owner_id)
        intensity = await service.get_expression_intensity(owner_id)
        return _emotion_state_view(snapshot, intensity)

    @app.get("/api/v1/emotion/events")
    async def emotion_events(
        request: Request,
        owner_id: Owner,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> EmotionEventPage:
        service = emotion_service(request)
        return EmotionEventPage(items=await service.history_for_owner(owner_id, limit))

    @app.get("/api/v1/settings/expression")
    async def expression_setting(
        request: Request, owner_id: Owner
    ) -> ExpressionSetting:
        service = emotion_service(request)
        return ExpressionSetting(
            expression_intensity=await service.get_expression_intensity(owner_id)
        )

    @app.get("/api/v1/settings/retention")
    async def retention_setting(request: Request, owner_id: Owner) -> RetentionView:
        return retention_view(
            await retention_service(request).get_policy(owner_id),
            current_locale(request.app),
        )

    @app.put("/api/v1/settings/retention")
    async def set_retention_setting(
        request: Request, body: RetentionInput, owner_id: Owner
    ) -> RetentionView:
        policy = await retention_service(request).update_policy(
            owner_id,
            retention_days=body.retention_days,
            archive_days=body.archive_days,
            expected_version=body.expected_version,
            now=datetime.now(UTC),
        )
        return retention_view(policy, current_locale(request.app))

    @app.get("/api/v1/ephemeral")
    async def ephemeral_status(request: Request, owner_id: Owner) -> EphemeralStatus:
        store = ephemeral_store(request)
        if store is None:
            return EphemeralStatus(active=False)
        return await store.ephemeral_status(owner_id)

    @app.post("/api/v1/ephemeral/start")
    async def ephemeral_start(
        request: Request, body: EphemeralStartInput, owner_id: Owner
    ) -> EphemeralStatus:
        store = ephemeral_store(request)
        if store is None:
            raise HTTPException(503)
        start = store.ephemeral_start
        if _accepts_keyword(start, "trace_id"):
            return await start(
                owner_id,
                recall_existing_memories=body.recall_existing_memories,
                trace_id=request.state.trace_id,
            )
        return await start(
            owner_id, recall_existing_memories=body.recall_existing_memories
        )

    @app.put("/api/v1/ephemeral/recall")
    async def ephemeral_recall(
        request: Request, body: EphemeralRecallInput, owner_id: Owner
    ) -> EphemeralStatus:
        store = ephemeral_store(request)
        if store is None:
            raise HTTPException(503)
        return await store.ephemeral_recall(owner_id, body.recall_existing_memories)

    @app.post("/api/v1/ephemeral/stop")
    async def ephemeral_stop(request: Request, owner_id: Owner) -> EphemeralStatus:
        store = ephemeral_store(request)
        if store is None:
            return EphemeralStatus(active=False)
        stop = store.ephemeral_stop
        if _accepts_keyword(stop, "trace_id"):
            return await stop(owner_id, trace_id=request.state.trace_id)
        return await stop(owner_id)

    @app.put("/api/v1/settings/expression")
    async def set_expression_setting(
        request: Request,
        body: ExpressionSetting,
        owner_id: Owner,
    ) -> ExpressionSetting:
        service = emotion_service(request)
        previous = await service.get_expression_intensity(owner_id)
        try:
            saved = await service.set_expression_intensity(
                owner_id, body.expression_intensity
            )
        except Exception:
            record_expression_config_audit(
                request,
                owner_id,
                changed_fields=["expression_intensity"],
                outcome="failed",
                reason="unavailable",
            )
            raise
        record_expression_config_audit(
            request,
            owner_id,
            changed_fields=(["expression_intensity"] if saved != previous else []),
            outcome="ok",
        )
        return ExpressionSetting(expression_intensity=saved)

    @app.get(
        "/api/v1/ops/metrics",
        response_class=PlainTextResponse,
        responses={
            200: {
                "content": {
                    "text/plain; version=0.0.4; charset=utf-8": {
                        "schema": {"type": "string"}
                    }
                }
            }
        },
    )
    async def ops_metrics(request: Request, owner_id: Owner) -> PlainTextResponse:
        snapshot = await collect_diagnostics(request, owner_id)
        provider_ids: set[UUID] = set()
        store = getattr(request.app.state, "providers_store", None)
        if store is not None:
            service = ProviderService(store, settings=ProviderAPISettings())
            provider_ids = await service.queue_metric_provider_ids(owner_id)
        return PlainTextResponse(
            _format_metrics(snapshot)
            + render_request_queue_metrics(provider_ids)
            + process_decision_metrics.render()
            + render_observability_metrics()
            + _emergency_metrics(request.app),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    def day_utc_bounds(request: Request, day: date) -> tuple[datetime, datetime]:
        resolver = getattr(request.app.state, "server_timezone_resolver", None)
        if isinstance(resolver, ServerTimezoneResolver):
            return resolver.day_utc_bounds(day)
        return ServerTimezoneResolver.day_utc_bounds_for_timezone(day, DEFAULT_TIMEZONE)

    async def query_message_page(
        request: Request,
        owner_id: UUID,
        *,
        after: int,
        limit: int,
        conversation_id: UUID | None,
        all_conversations: bool,
        q: str | None,
        from_at: datetime | None,
        to_at: datetime | None,
        from_date: str | None = None,
        to_date: str | None = None,
    ) -> MessagePage:
        if (from_at is not None or to_at is not None) and (
            from_date is not None or to_date is not None
        ):
            raise HTTPException(422)
        if from_at is not None and to_at is not None and from_at > to_at:
            raise HTTPException(422)
        parsed_from: date | None = None
        parsed_to: date | None = None
        try:
            if from_date is not None:
                parsed_from = date.fromisoformat(from_date)
            if to_date is not None:
                parsed_to = date.fromisoformat(to_date)
        except ValueError:
            raise HTTPException(422) from None
        if (
            parsed_from is not None
            and parsed_to is not None
            and parsed_from > parsed_to
        ):
            raise HTTPException(422)
        try:
            from_bound = (
                day_utc_bounds(request, parsed_from)[0]
                if parsed_from is not None
                else from_at
            )
            to_before = (
                day_utc_bounds(request, parsed_to)[1] if parsed_to is not None else None
            )
        except OverflowError:
            raise HTTPException(422) from None
        query_text = q.strip() if q and q.strip() else None
        items = await repository(request).messages(
            owner_id,
            after,
            limit + 1,
            conversation_id=conversation_id,
            all_conversations=all_conversations,
            query=query_text,
            from_at=from_bound,
            to_at=to_at,
            to_before=to_before,
        )
        has_more = len(items) > limit
        page_items = items[:limit]
        next_cursor = (
            after + limit
            if all_conversations and has_more
            else page_items[-1].sequence
            if has_more
            else None
        )
        return MessagePage(items=page_items, next_cursor=next_cursor)

    @app.get("/api/v1/conversations")
    async def conversations(
        request: Request,
        owner_id: Owner,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> ConversationPage:
        items = await repository(request).conversations(
            owner_id, limit + 1, after=after
        )
        return ConversationPage(
            items=items[:limit],
            next_cursor=after + limit if len(items) > limit else None,
        )

    @app.get("/api/v1/conversations/active")
    async def active(request: Request, owner_id: Owner) -> Conversation:
        return await repository(request).active(owner_id)

    @app.get("/api/v1/conversations/{conversation_id}")
    async def conversation_detail(
        request: Request,
        conversation_id: UUID,
        owner_id: Owner,
    ) -> Conversation:
        return await repository(request).conversation(owner_id, conversation_id)

    @app.post("/api/v1/conversations/{conversation_id}/archive")
    async def archive_conversation(
        request: Request, conversation_id: UUID, owner_id: Owner
    ) -> Conversation:
        archive = getattr(repository(request), "archive_conversation", None)
        if not callable(archive):
            raise HTTPException(404)
        return await archive(owner_id, conversation_id, datetime.now(UTC))

    @app.delete("/api/v1/conversations/{conversation_id}")
    async def delete_conversation(
        request: Request, conversation_id: UUID, owner_id: Owner
    ) -> dict[str, bool]:
        delete = getattr(repository(request), "delete_conversation", None)
        if not callable(delete):
            raise HTTPException(404)
        await delete(owner_id, conversation_id, datetime.now(UTC))
        return {"deleted": True}

    @app.get("/api/v1/conversations/{conversation_id}/messages")
    async def conversation_messages(
        request: Request,
        conversation_id: UUID,
        owner_id: Owner,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        q: Annotated[str | None, Query(max_length=200)] = None,
        from_at: Annotated[datetime | None, Query(alias="from")] = None,
        to_at: Annotated[datetime | None, Query(alias="to")] = None,
        from_date: Annotated[
            str | None, Query(alias="from_date", pattern=r"^\d{4}-\d{2}-\d{2}$")
        ] = None,
        to_date: Annotated[
            str | None, Query(alias="to_date", pattern=r"^\d{4}-\d{2}-\d{2}$")
        ] = None,
    ) -> MessagePage:
        return await query_message_page(
            request,
            owner_id,
            after=after,
            limit=limit,
            conversation_id=conversation_id,
            all_conversations=False,
            q=q,
            from_at=from_at,
            to_at=to_at,
            from_date=from_date,
            to_date=to_date,
        )

    @app.get("/api/v1/messages")
    async def messages(
        request: Request,
        owner_id: Owner,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        conversation_id: UUID | None = None,
        scope: Literal["active", "all"] = "active",
        q: Annotated[str | None, Query(max_length=200)] = None,
        from_at: Annotated[datetime | None, Query(alias="from")] = None,
        to_at: Annotated[datetime | None, Query(alias="to")] = None,
        from_date: Annotated[
            str | None, Query(alias="from_date", pattern=r"^\d{4}-\d{2}-\d{2}$")
        ] = None,
        to_date: Annotated[
            str | None, Query(alias="to_date", pattern=r"^\d{4}-\d{2}-\d{2}$")
        ] = None,
    ) -> MessagePage:
        return await query_message_page(
            request,
            owner_id,
            after=after,
            limit=limit,
            conversation_id=conversation_id,
            all_conversations=scope == "all" and conversation_id is None,
            q=q,
            from_at=from_at,
            to_at=to_at,
            from_date=from_date,
            to_date=to_date,
        )

    @app.post("/api/v1/turns", status_code=202)
    async def submit(
        request: Request,
        body: TurnInput,
        idempotency_key: Annotated[UUID, Header()],
        owner_id: Owner,
    ) -> Turn:
        if len(body.attachment_ids) > DEFAULT_LIMITS.max_per_message:
            raise HTTPException(422)
        turn = await repository(request).submit(
            owner_id,
            idempotency_key,
            body.text,
            request.state.trace_id,
            attachment_ids=tuple(body.attachment_ids),
        )
        queued_trace = dict(get_trace_dict() or {})
        if (
            "trace_id" not in queued_trace
            and getattr(request.state, "trace_id", None) is not None
        ):
            queued_trace["trace_id"] = str(request.state.trace_id)
        queued_trace.setdefault("turn_id", str(turn.id))
        queued_trace.setdefault("job_id", str(turn.id))
        emit(
            "chat",
            "chat.turn.queued",
            level="info",
            message="",
            outcome="ok",
            fields={"state": turn.state},
            trace=queued_trace,
        )
        speech_enabled = body.speech and body.mode == "normal"
        speech_output.start_turn(
            owner_id,
            turn.id,
            enabled=speech_enabled,
            mode=body.mode,
        )
        wakeup = getattr(request.app.state, "wakeup", None)
        if wakeup is not None:
            await wakeup.signal()
        return turn

    @app.put("/api/v1/turns/{turn_id}/cancellation")
    async def cancel(request: Request, turn_id: UUID, owner_id: Owner) -> Turn:
        turn = await repository(request).cancel(owner_id, turn_id)
        await speech_output.stop_turn(owner_id, turn_id)
        return turn

    @app.put("/api/v1/speech/output")
    async def set_speech_output(
        request: Request, body: SpeechOutputInput, owner_id: Owner
    ) -> dict[str, bool]:
        del request
        if not body.enabled:
            await speech_output.disable_owner(owner_id)
        return {"enabled": body.enabled}

    @app.get("/api/v1/events")
    async def events(
        request: Request,
        owner_id: Owner,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        owner_after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> EventPage:
        store = repository(request)
        chat_batch = await store.events(owner_id, after, limit + 1)
        owner_batch = await owner_events_from(store, owner_id, owner_after, limit + 1)
        merged = merge_realtime_events(chat_batch, owner_batch)
        page = merged[:limit]
        remaining = merged[limit:]
        included_chat = [e for e in page if not isinstance(e, OwnerEvent)]
        included_owner = [e for e in page if isinstance(e, OwnerEvent)]
        has_more_chat = any(not isinstance(e, OwnerEvent) for e in remaining)
        has_more_owner = any(isinstance(e, OwnerEvent) for e in remaining)
        next_cursor = (
            (included_chat[-1].seq if included_chat else after)
            if has_more_chat
            else None
        )
        next_owner_cursor = (
            (included_owner[-1].seq if included_owner else owner_after)
            if has_more_owner
            else None
        )
        return EventPage(
            items=page,
            next_cursor=next_cursor,
            next_owner_cursor=next_owner_cursor,
        )

    @app.get(
        "/api/v1/events/stream",
        response_class=StreamingResponse,
        responses={
            200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}
        },
    )
    async def stream(
        request: Request,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        owner_after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    ) -> StreamingResponse:
        try:
            parsed_chat, parsed_owner = parse_last_event_id(last_event_id)
        except ValueError:
            raise HTTPException(422) from None
        auth_service = getattr(app.state, "auth", None)
        binding: Any = None
        if auth_service is None or authorize is not None:
            owner_id = await authenticate(request)
        else:
            binding = await auth_service.authorize_connection(
                request, purpose="events_sse"
            )
            owner_id = binding.owner_id
        chat_cursor = max(after, parsed_chat or 0)
        owner_cursor = max(owner_after, parsed_owner or 0)
        store = repository(request)
        initial_chat = await store.events(owner_id, chat_cursor, 100)
        initial_owner = await owner_events_from(store, owner_id, owner_cursor, 100)
        initial = merge_realtime_events(initial_chat, initial_owner)

        content_policy = getattr(app.state, "content_policy", None)

        async def frames() -> AsyncIterator[str]:
            nonlocal chat_cursor, owner_cursor
            tracker = StreamSessionTracker(content_policy=content_policy)
            tracker.started()
            subscription = speech_output.hub.subscribe(owner_id)
            transient_hub = getattr(store, "transient_events", None)
            transient_subscription = (
                transient_hub.subscribe(owner_id) if transient_hub is not None else None
            )
            registration = None
            revocation_event: asyncio.Event | None = None
            if auth_service is not None and binding is not None:
                registration = auth_service.register_connection(
                    binding.session_id, binding.device_id, binding.owner_id
                )
                revocation_event = registration.event
            try:
                batch = initial
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 30.0
                last_db_check = loop.time()
                # Revalidate the bound session and listen for revocation wake-ups.
                while loop.time() < deadline:
                    if revocation_event is not None and revocation_event.is_set():
                        tracker.cancelled(reason="revoked")
                        return
                    if binding is not None and auth_service is not None:
                        if loop.time() - last_db_check >= CONNECTION_DB_RECHECK_SECONDS:
                            last_db_check = loop.time()
                            if not await auth_service.connection_valid(
                                session_id=binding.session_id,
                                device_id=binding.device_id,
                                owner_id=binding.owner_id,
                            ):
                                tracker.cancelled(reason="revoked")
                                return
                    else:
                        try:
                            authenticated_owner = await authenticate(
                                request, revalidate=True
                            )
                        except HTTPException, AuthUnavailable:
                            tracker.cancelled(reason="unauthenticated")
                            return
                        if authenticated_owner != owner_id:
                            tracker.cancelled(reason="unauthenticated")
                            return
                    had_events = bool(batch)
                    for event in batch:
                        if isinstance(event, OwnerEvent):
                            owner_cursor = event.seq
                            if event.type in {
                                "conversation.changed",
                                "character.changed",
                            }:
                                chat_cursor = _conversation_event_seq(event.payload)
                        else:
                            chat_cursor = event.seq
                        yield (
                            f"id: {sse_event_id(chat_cursor, owner_cursor)}"
                            f"\ndata: {event.model_dump_json()}\n\n"
                        )
                    for item in subscription.drain():
                        had_events = True
                        yield (
                            f"data: {json.dumps(item, separators=(',', ':'), ensure_ascii=False)}"
                            "\n\n"
                        )
                    if transient_subscription is not None:
                        for item in transient_subscription.drain():
                            had_events = True
                            if item.get("type") in {
                                "conversation.changed",
                                "character.changed",
                            }:
                                payload = item.get("payload")
                                if isinstance(payload, dict):
                                    chat_cursor = _conversation_event_seq(payload)
                            yield (
                                f"data: {json.dumps(item, separators=(',', ':'), ensure_ascii=False)}"
                                "\n\n"
                            )
                    if not had_events:
                        yield ": keepalive\n\n"
                    if len(batch) < 100:
                        await subscription.wait(0.25)
                    try:
                        chat_batch = await store.events(owner_id, chat_cursor, 100)
                        owner_batch = await owner_events_from(
                            store, owner_id, owner_cursor, 100
                        )
                        batch = merge_realtime_events(chat_batch, owner_batch)
                    except ChatUnavailable:
                        tracker.failed(reason="unavailable")
                        return
            except asyncio.CancelledError:
                tracker.cancelled(reason="client_cancelled")
                raise
            except GeneratorExit:
                tracker.cancelled(reason="client_cancelled")
                raise
            except Exception as exc:
                tracker.failed(error=exc)
                raise
            finally:
                if registration is not None:
                    registration.unregister()
                speech_output.hub.unsubscribe(owner_id, subscription)
                if transient_hub is not None and transient_subscription is not None:
                    transient_hub.unsubscribe(owner_id, transient_subscription)
                tracker.finish()

        return StreamingResponse(
            frames(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    @app.websocket("/api/v1/events/ws")
    async def websocket_events(
        socket: WebSocket,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        owner_after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    ) -> None:
        tracker = StreamSessionTracker(
            content_policy=getattr(app.state, "content_policy", None)
        )
        tracker.started()
        auth = getattr(app.state, "auth", None)
        if auth is None:
            tracker.failed(reason="unavailable")
            await socket.close(code=1008)
            return
        owner_id: UUID | None = None
        binding: Any = None
        registration: Any = None
        revocation_event: asyncio.Event | None = None
        subscription: SpeechSubscription | None = None
        transient_hub: Any = None
        transient_subscription: Any = None
        receive: asyncio.Task[Any] | None = None
        try:
            binding = await auth.authorize_connection(socket, purpose="events_ws")
            owner_id = binding.owner_id
            await socket.accept()
            registration = auth.register_connection(
                binding.session_id, binding.device_id, binding.owner_id
            )
            revocation_event = registration.event
            chat_cursor = after
            owner_cursor = owner_after
            subscription = speech_output.hub.subscribe(owner_id)
            initial_store = getattr(app.state, "chat", None)
            transient_hub = (
                getattr(initial_store, "transient_events", None)
                if initial_store is not None
                else None
            )
            if transient_hub is not None:
                transient_subscription = transient_hub.subscribe(owner_id)
            loop = asyncio.get_running_loop()
            last_db_check = loop.time()
            last_reproof = loop.time()
            reproof_challenge: str | None = None
            reproof_deadline: float | None = None
            while True:
                now_mono = loop.time()
                if revocation_event is not None and revocation_event.is_set():
                    tracker.cancelled(reason="revoked")
                    await socket.close(code=1008)
                    return
                if (
                    reproof_challenge is not None
                    and reproof_deadline is not None
                    and now_mono >= reproof_deadline
                ):
                    tracker.cancelled(reason="reproof_timeout")
                    await socket.close(code=1008)
                    return
                if now_mono - last_db_check >= CONNECTION_DB_RECHECK_SECONDS:
                    last_db_check = now_mono
                    if not await auth.connection_valid(
                        session_id=binding.session_id,
                        device_id=binding.device_id,
                        owner_id=binding.owner_id,
                    ):
                        tracker.cancelled(reason="revoked")
                        await socket.close(code=1008)
                        return
                if (
                    reproof_challenge is None
                    and binding.via_ticket
                    and binding.binding_level >= 1
                    and binding.session_id is not None
                    and binding.device_id is not None
                    and now_mono - last_reproof
                    >= auth.settings.connection_reproof_seconds
                ):
                    try:
                        challenge = await auth.issue_connection_reproof_challenge(
                            binding.session_id, binding.device_id
                        )
                    except HTTPException, AuthUnavailable:
                        tracker.failed(reason="unavailable")
                        await socket.close(code=1008)
                        return
                    reproof_challenge = challenge
                    reproof_deadline = now_mono + _reproof_timeout(auth)
                    await socket.send_json(_reproof_challenge_frame(auth, challenge))
                if receive is None:
                    receive = asyncio.create_task(socket.receive_json())
                if receive.done():
                    try:
                        message = receive.result()
                    except WebSocketDisconnect:
                        tracker.cancelled(reason="client_cancelled")
                        return
                    except RuntimeError, ValueError:
                        message = None
                    receive = None
                    fields = parse_reproof_frame(message)
                    if fields is not None and reproof_challenge is not None:
                        challenge_value, proof_value = fields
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
                                tracker.cancelled(reason="reproof_failed")
                                await socket.close(code=1008)
                                return
                            reproof_challenge = None
                            reproof_deadline = None
                            last_reproof = loop.time()
                        else:
                            tracker.cancelled(reason="reproof_failed")
                            await socket.close(code=1008)
                            return
                store = getattr(app.state, "chat", None)
                if store is None:
                    raise ChatUnavailable
                chat_batch = await store.events(owner_id, chat_cursor, 100)
                owner_batch = await owner_events_from(
                    store, owner_id, owner_cursor, 100
                )
                batch = merge_realtime_events(chat_batch, owner_batch)
                for event in batch:
                    if isinstance(event, OwnerEvent):
                        owner_cursor = event.seq
                        if event.type in {"conversation.changed", "character.changed"}:
                            chat_cursor = _conversation_event_seq(event.payload)
                    else:
                        chat_cursor = event.seq
                    await socket.send_json(event.model_dump(mode="json"))
                ephemeral = subscription.drain()
                for item in ephemeral:
                    await socket.send_json(item)
                if transient_subscription is not None:
                    for item in transient_subscription.drain():
                        ephemeral.append(item)
                        if item.get("type") in {
                            "conversation.changed",
                            "character.changed",
                        }:
                            payload = item.get("payload")
                            if isinstance(payload, dict):
                                chat_cursor = _conversation_event_seq(payload)
                        await socket.send_json(item)
                if not batch and not ephemeral:
                    await socket.send_json({"type": "keepalive"})
                if len(batch) < 100:
                    await subscription.wait(0.25)
        except HTTPException, AuthUnavailable, ChatUnavailable, ChatMissing:
            tracker.failed(reason="unavailable")
            with suppress(WebSocketDisconnect, RuntimeError):
                await socket.close(code=1008)
        except WebSocketDisconnect:
            tracker.cancelled(reason="client_cancelled")
            return
        except asyncio.CancelledError:
            tracker.cancelled(reason="client_cancelled")
            raise
        except Exception as exc:
            tracker.failed(error=exc)
            raise
        finally:
            if receive is not None:
                if not receive.done():
                    receive.cancel()
                await asyncio.gather(receive, return_exceptions=True)
            if registration is not None:
                registration.unregister()
            if owner_id is not None and subscription is not None:
                speech_output.hub.unsubscribe(owner_id, subscription)
            if (
                owner_id is not None
                and transient_hub is not None
                and transient_subscription is not None
            ):
                transient_hub.unsubscribe(owner_id, transient_subscription)
            tracker.finish()

    from pda_api.voice import install_voice

    install_voice(app)
    return app


def _app_for_process() -> FastAPI:
    return create_app()


app = _app_for_process()
