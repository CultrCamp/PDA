import asyncio
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from pda_agent_runtime.llm_gateway import LLMGatewayBusy
from pda_agent_runtime.llm_slot import LLMSlotUnavailable
from pda_agent_runtime.main_agent import ChatTurnLifecycle, MainAgent
from pda_agent_runtime.permission_filter import (
    NeutralPermissionFilter,
    NeutralRouter,
)
from pda_agent_runtime.reply_format import (
    ReplyContent,
    ReplyDelta,
    raw_jsonc_dedup_key,
)
from pda_agent_runtime.specialist.tools import (
    ResultAllowlistSource,
    ToolClassSource,
)
from pda_agent_runtime.tool_loop import ToolLoopError
from pda_agents import AgentManifest, AgentManifestRegistry, AgentRole
from pda_attachments import (
    DEFAULT_LIMITS,
    AttachmentContextItem,
    build_attachment_context,
)
from pda_attachments.text import clean_text
from pda_emotion import EmotionEngine, EmotionRole, TurnEmotionContext
from pda_logging import LogLevel, get_logger
from pda_logging.content import (
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentCategory,
    ContentSinkProtocol,
)
from pda_logging.context import (
    child_span,
    create_task_with_context,
    get_trace,
    start_trace,
    trace_scope,
)
from pda_logging.metrics import counter as _metric_counter
from pda_logging.metrics import summary as _metric_summary
from pda_mcp.manager import MCPManager
from pda_mcp.widgets import (
    RenderedWidget,
    WidgetEngine,
    WidgetRenderError,
    WidgetRequest,
)
from pda_memory import (
    MemoryEngine,
    MemoryQuery,
    MemoryRole,
    MemoryTurnContext,
    PersonalityEngine,
    PersonalityExperienceContext,
    PersonalityExperienceRole,
)
from pda_persistence.chat import (
    AttachmentStorageUnavailable,
    ChatRole,
    ChatUnavailable,
    TurnAttachment,
)
from pda_persistence.parts import (
    StoredPart,
    TextPart,
    WidgetPart,
    WidgetRecord,
    WidgetSpecPart,
    validate_reply_parts,
)
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.resources import Wakeup
from pda_providers.llm import (
    LLMCaptureContext,
    LLMProviderError,
    LLMStreamRef,
    LLMToolCall,
    classify_llm_error,
)
from pda_providers.vision import VisionProvider, VisionRequest
from pda_security.permission_filter import (
    MCPPermissionFilter,
    PermissionConversationEntry,
)
from pda_security.service import ToolService
from pda_security.tools import Principal, ToolError
from pda_worker.chat_tools import ChatToolSession, build_chat_tool_session

logger = logging.getLogger(__name__)
_CHAT_EVENT_LOGGER = get_logger("chat")

# Low-cardinality memory recall families (#41): bounded outcome only.
_MEMORY_RECALLS_TOTAL = _metric_counter(
    "pda_memory_recalls_total",
    "Memory recall operations by outcome.",
)
_MEMORY_RECALL_DURATION_SECONDS = _metric_summary(
    "pda_memory_recall_duration_seconds",
    "Memory recall duration in seconds by outcome.",
)


def _observe_memory_recall(outcome: str, started: float) -> None:
    try:
        _MEMORY_RECALLS_TOTAL.inc({"outcome": outcome})
        _MEMORY_RECALL_DURATION_SECONDS.observe(
            {"outcome": outcome}, max(0.0, time.monotonic() - started)
        )
    except Exception:  # noqa: BLE001 - metrics must never break chat
        return


def _persisted_queue_wait_ms(claim: Claim) -> int:
    """Return the wall-clock queue wait from the persisted enqueue timestamp."""

    queued_at = getattr(claim, "queued_at", None)
    if not isinstance(queued_at, datetime):
        queued_at = getattr(claim.turn, "created_at", None)
    if not isinstance(queued_at, datetime):
        return 0
    if queued_at.tzinfo is None:
        queued_at = queued_at.replace(tzinfo=UTC)
    delta_ms = (datetime.now(UTC) - queued_at).total_seconds() * 1000.0
    if delta_ms <= 0:
        return 0
    return round(delta_ms)


def _emit_lease_lost(*, reason: str, stage: str) -> None:
    safe_reason = _safe_chat_reason(reason, default="unavailable")
    safe_stage = stage if stage in _FAILURE_STAGES else "persist"
    try:
        _CHAT_EVENT_LOGGER.emit(
            "chat.worker.lease_lost",
            level=LogLevel.WARNING,
            message="",
            outcome="failed",
            reason=safe_reason,
            fields={"stage": safe_stage, "reason": safe_reason},
        )
    except Exception:  # noqa: BLE001 - logging must never break a turn
        return


VISION_UNAVAILABLE_NOTE = (
    "[This image could not be analyzed: no vision capability is configured or "
    "the analysis failed. Tell the owner the image could not be read.]"
)
VISION_FAILED_NOTE = (
    "[This image could not be analyzed because the vision provider failed. "
    "Tell the owner the image could not be read.]"
)
NO_TEXT_NOTE = "[No extractable text was found in this document.]"
DEFAULT_FRAME_MIME = "image/jpeg"

FrameContextResult = str | tuple[str, str]
FrameContextResolver = Callable[[Claim], Awaitable[FrameContextResult | None]]


def _split_frame_context(value: object) -> tuple[str, str]:
    """Accept the legacy text-only resolver and the (text, mime) form."""
    if isinstance(value, str):
        return value, DEFAULT_FRAME_MIME
    if isinstance(value, tuple) and len(value) == 2:
        text, mime = value
        if isinstance(text, str):
            normalized = mime.strip() if isinstance(mime, str) else ""
            return text, normalized or DEFAULT_FRAME_MIME
    return "", DEFAULT_FRAME_MIME


def with_attachment_context(
    history: list[tuple[ChatRole, str]], block: str
) -> list[tuple[ChatRole, str]]:
    """Append the untrusted attachment block to the latest user message only."""
    updated = list(history)
    for index in range(len(updated) - 1, -1, -1):
        role, text = updated[index]
        if role == "user":
            updated[index] = (role, f"{text}\n\n{block}")
            return updated
    updated.append(("user", block))
    return updated


def _reply_failure_code(exc: Exception) -> str:
    if isinstance(exc, ToolLoopError):
        return exc.code
    if isinstance(exc, AttachmentStorageUnavailable):
        return "storage_unavailable"
    if isinstance(exc, LLMGatewayBusy):
        return "provider_busy"
    if isinstance(exc, LLMProviderError):
        _, classified = classify_llm_error(exc)
        return "reply_failed" if classified == "provider_error" else classified
    return "reply_failed"


_TOOL_LOOP_LIMIT_CODES: frozenset[str] = frozenset(
    {"model_step_limit_exceeded", "tool_call_limit_exceeded"}
)
_FAILURE_STAGES: frozenset[str] = frozenset(
    {"llm", "tool", "reply_parse", "widget", "persist"}
)
# Align the renewal timeout with the database statement timeout so a slow
# but healthy database is not misreported as lease loss.
_LEASE_RENEW_TIMEOUT_SECONDS = 5.0
_SAFE_CHAT_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _safe_chat_reason(value: object, *, default: str) -> str:
    if isinstance(value, str) and _SAFE_CHAT_REASON_RE.match(value):
        return value
    return default


def _chat_failure_reason(exc: Exception, *, persistence_code: str) -> str:
    """Map a turn failure to a stable safe reason code (never raw text)."""

    if isinstance(exc, ToolLoopError):
        if exc.code in _TOOL_LOOP_LIMIT_CODES:
            return "tool_loop_limit"
        return _safe_chat_reason(exc.code, default="operation_failed")
    if isinstance(exc, LLMGatewayBusy):
        return "provider_busy"
    if isinstance(exc, LLMProviderError):
        return _safe_chat_reason(persistence_code, default="operation_failed")
    if isinstance(exc, ToolError):
        return _safe_chat_reason(exc.code, default="operation_failed")
    if isinstance(exc, WidgetRenderError):
        return _safe_chat_reason(exc.code, default="operation_failed")
    if isinstance(exc, ValueError):
        return "reply_failed"
    if isinstance(exc, AttachmentStorageUnavailable):
        return "storage_unavailable"
    if isinstance(exc, ChatUnavailable):
        return "unavailable"
    return _safe_chat_reason(persistence_code, default="operation_failed")


def _chat_failure_stage(exc: Exception, lifecycle: ChatTurnLifecycle) -> str:
    hint = lifecycle.failure_stage_hint
    if hint in _FAILURE_STAGES:
        return hint
    if isinstance(exc, (LLMProviderError, LLMGatewayBusy)):
        return "llm"
    if isinstance(exc, ToolError):
        return "tool"
    if isinstance(exc, ToolLoopError):
        if exc.code in _TOOL_LOOP_LIMIT_CODES:
            return "tool"
        return "reply_parse"
    if isinstance(exc, WidgetRenderError):
        return "widget"
    if isinstance(exc, ValueError):
        return "reply_parse"
    if isinstance(exc, (AttachmentStorageUnavailable, ChatUnavailable)):
        return "persist"
    return "llm"


def _turn_trace_scope(claim: Claim) -> AbstractContextManager[Any]:
    """Bind the chat turn's trace, turn and job IDs around worker execution."""

    trace_id = str(claim.turn.trace_id)
    turn_id = str(claim.turn.id)
    request_id = str(claim.request_id)
    current = get_trace()
    if current is not None and current.trace_id == trace_id:
        updates: dict[str, Any] = {"turn_id": turn_id, "request_id": request_id}
        if current.job_id is None:
            # The chat job row and turn row share the same ID.
            updates["job_id"] = turn_id
        return child_span(**updates)
    return trace_scope(
        start_trace(
            trace_id=trace_id,
            turn_id=turn_id,
            job_id=turn_id,
            request_id=request_id,
        )
    )


def _spawn_task[T](coro: Coroutine[Any, Any, T], *, name: str) -> asyncio.Task[T]:
    """Schedule a background task with an explicit copy of the trace context."""

    if get_trace() is None:
        return asyncio.create_task(coro, name=name)
    return create_task_with_context(coro, name=name)


def _widget_record(rendered: RenderedWidget) -> WidgetRecord:
    part = WidgetPart(
        widget_id=rendered.widget_id,
        mode=rendered.mode,
        html=rendered.html,
        template_hash=rendered.template_hash,
        widget_version=rendered.version,
    )
    return WidgetRecord(
        part=part,
        template=rendered.template,
        guideline=rendered.guideline,
        source=rendered.source,
        data=rendered.data,
    )


class ChatWorker:
    def __init__(
        self,
        store: PostgresChat,
        main: MainAgent,
        owner_id: UUID,
        *,
        lease_renew_interval_seconds: float = 2.0,
        emotion: EmotionEngine | None = None,
        emotion_role: EmotionRole | None = None,
        memory: MemoryEngine | None = None,
        memory_role: MemoryRole | None = None,
        personality: PersonalityEngine | None = None,
        personality_role: PersonalityExperienceRole | None = None,
        widget_engine: WidgetEngine | None = None,
        tool_service: ToolService | None = None,
        mcp_manager: MCPManager | None = None,
        vision: VisionProvider | None = None,
        vision_model: str = "",
        frame_context: FrameContextResolver | None = None,
        principal_mode: Literal["enforce", "disabled"] = "enforce",
        chat_logging: bool = False,
        content_policy: ContentCapturePolicy | None = None,
        content_sink: ContentSinkProtocol | None = None,
        result_allowlists: ResultAllowlistSource | None = None,
        manifest: AgentManifest | None = None,
        tool_classes: ToolClassSource | None = None,
        permission_filter: MCPPermissionFilter | None = None,
    ) -> None:
        self._store = store
        self._main = main
        self._owner_id = owner_id
        self._worker_id = uuid4()
        self._emotion = emotion
        self._emotion_role = emotion_role or EmotionRole()
        self._memory = memory
        self._memory_role = memory_role or MemoryRole()
        self._personality = personality
        self._personality_role = personality_role or PersonalityExperienceRole()
        self._widget_engine = widget_engine or WidgetEngine()
        self._tool_service = tool_service
        self._mcp_manager = mcp_manager
        self._vision = vision
        self._vision_model = vision_model
        self._frame_context = frame_context
        self._principal_mode = principal_mode
        self._chat_logging = chat_logging
        if content_policy is not None and content_sink is not None:
            raise ValueError("Specify either content_policy or content_sink, not both")
        if content_policy is None:
            content_policy = ContentCapturePolicy(
                ContentCaptureConfig(chat_logging=chat_logging),
                content_sink,
            )
        self._content_policy = content_policy
        self._result_allowlists = result_allowlists
        self._manifest = manifest or AgentManifestRegistry.load_default().get(
            AgentRole.MAIN
        )
        self._tool_classes = tool_classes
        self._permission_filter_override = permission_filter
        self._neutral_permission_filter_gateway: object | None = None
        self._permission_filter: MCPPermissionFilter | None = permission_filter
        if self._permission_filter is None:
            self._permission_filter = self._build_neutral_permission_filter()
        if (
            not math.isfinite(lease_renew_interval_seconds)
            or not 0 < lease_renew_interval_seconds <= 2
        ):
            raise ValueError("Lease renewal interval must be in (0, 2] seconds")
        self._lease_renew_interval_seconds = lease_renew_interval_seconds

    def _build_neutral_permission_filter(self) -> NeutralPermissionFilter | None:
        """Build the neutral filter only when the gateway exposes a router route."""
        self._neutral_permission_filter_gateway = None
        gateway = self._main.gateway
        try:
            primary = getattr(gateway, "primary", None)
        except Exception:  # noqa: BLE001 - unreadable router route fails closed.
            return None
        if primary is None:
            return None
        self._neutral_permission_filter_gateway = gateway
        return NeutralPermissionFilter(cast(NeutralRouter, gateway))

    def _turn_permission_filter(self) -> MCPPermissionFilter | None:
        """Return the explicit filter or one bound to the current turn gateway."""
        if self._permission_filter_override is not None:
            return self._permission_filter_override
        if self._main.gateway is not self._neutral_permission_filter_gateway:
            self._permission_filter = self._build_neutral_permission_filter()
        return self._permission_filter

    async def _record_blocked(
        self,
        *,
        reason: str,
        request_id: UUID | None,
        owner_epoch: int | None = None,
        unknown_reason: str | None = None,
    ) -> bool:
        await self._store.record_worker_heartbeat(self._worker_id, "blocked")
        logger.warning(
            "chat_worker_blocked reason=%s request_id=%s owner_epoch=%s unknown_reason=%s",
            reason,
            request_id,
            owner_epoch,
            unknown_reason,
        )
        return False

    async def tick(self) -> bool:
        async with self._store.worker_lock() as acquired:
            if not acquired:
                return False
            try:
                previous = self._main.gateway.active_request_id
            except LLMSlotUnavailable, OSError:
                return await self._record_blocked(
                    reason="slot_unavailable", request_id=None
                )
            if previous is not None:
                try:
                    await self._main.gateway.confirm_termination(previous)
                    remaining = self._main.gateway.active_request_id
                except LLMSlotUnavailable, OSError:
                    return await self._record_blocked(
                        reason="slot_unavailable", request_id=previous
                    )
                if remaining is not None:
                    reason = "slot_held"
                    owner_epoch: int | None = None
                    unknown_reason: str | None = None
                    slot_state_getter = getattr(self._main.gateway, "slot_state", None)
                    if callable(slot_state_getter):
                        try:
                            slot_state = slot_state_getter()
                        except LLMSlotUnavailable, OSError:
                            slot_state = None
                        if slot_state is not None:
                            reason = slot_state.lifecycle_state
                            owner_epoch = slot_state.owner_epoch
                            unknown_reason = slot_state.unknown_reason
                    return await self._record_blocked(
                        reason=reason,
                        request_id=remaining,
                        owner_epoch=owner_epoch,
                        unknown_reason=unknown_reason,
                    )
            await self._store.record_worker_heartbeat(self._worker_id, "ready")
            claim = await self._store.claim(self._owner_id, self._worker_id)
            if claim is None:
                return False
            await self._process(claim)
            return True

    async def run(self, wakeup: Wakeup, poll_interval: float = 1.0) -> None:
        while True:
            try:
                if await self.tick():
                    continue
            except ChatUnavailable:
                logging.getLogger(__name__).warning("chat_worker_storage_unavailable")
            await wakeup.wait(poll_interval)

    async def _process(self, claim: Claim) -> None:
        with _turn_trace_scope(claim):
            lifecycle = ChatTurnLifecycle(turn_id=str(claim.turn.id))
            lifecycle.mark_claimed()
            lifecycle.mark_started(queue_wait_ms=_persisted_queue_wait_ms(claim))
            try:
                reply, history, parts = await self._maintained_reply(
                    claim, lifecycle=lifecycle
                )
                # The renewal task is stopped before finalization. Refresh once more
                # so finish has a full lease and cannot race a background renewal.
                try:
                    await self._renew_lease(claim)
                except ChatUnavailable:
                    lifecycle.set_failure_hint(
                        stage="persist", reason="cancel_confirmation_failed"
                    )
                    raise
                if reply is None:
                    try:
                        with lifecycle.persist_span():
                            await self._store.finish(claim, "chat.cancelled")
                    except BaseException:
                        lifecycle.set_failure_hint(stage="persist")
                        raise
                    lifecycle.finish(
                        outcome="cancelled", reason="cancelled", cancelled=True
                    )
                else:
                    try:
                        with lifecycle.persist_span():
                            await self._store.finish(
                                claim, "chat.completed", reply=reply, parts=parts
                            )
                    except BaseException:
                        lifecycle.set_failure_hint(stage="persist")
                        raise
                    lifecycle.finish(outcome="ok")
                    await self._apply_emotion(claim, history, reply)
                    await self._apply_memory(claim, history, reply)
                    await self._apply_personality(claim, history, reply)
            except (
                AttachmentStorageUnavailable,
                LLMProviderError,
                LLMGatewayBusy,
                ValueError,
                ToolLoopError,
                ToolError,
                WidgetRenderError,
            ) as exc:
                code = (
                    exc.code if isinstance(exc, ToolError) else _reply_failure_code(exc)
                )
                logging.getLogger(__name__).warning(
                    "chat_failed code=%s trace_id=%s job_id=%s request_id=%s",
                    code,
                    claim.turn.trace_id,
                    claim.turn.id,
                    claim.request_id,
                )
                try:
                    await self._renew_lease(claim)
                except ChatUnavailable:
                    # Lease refresh failure must not skip the failure record.
                    # finish() still fences on the persisted lease/owner and raises
                    # ChatUnavailable if ownership is really lost (fail-closed).
                    pass
                try:
                    with lifecycle.persist_span():
                        await self._store.finish(claim, "chat.failed", code=code)
                except ChatUnavailable:
                    _emit_lease_lost(
                        reason=lifecycle.failure_reason_hint or "unavailable",
                        stage=lifecycle.failure_stage_hint or "persist",
                    )
                    lifecycle.finish(
                        outcome="failed",
                        reason=lifecycle.failure_reason_hint or "unavailable",
                        failure_stage=lifecycle.failure_stage_hint or "persist",
                        cancelled=False,
                    )
                    raise
                except Exception:
                    lifecycle.finish(
                        outcome="failed",
                        reason="operation_failed",
                        failure_stage="persist",
                        cancelled=False,
                    )
                    raise
                lifecycle.finish(
                    outcome="failed",
                    reason=lifecycle.failure_reason_hint
                    or _chat_failure_reason(exc, persistence_code=code),
                    failure_stage=_chat_failure_stage(exc, lifecycle),
                    cancelled=False,
                )
            except ChatUnavailable:
                _emit_lease_lost(
                    reason=lifecycle.failure_reason_hint or "unavailable",
                    stage=lifecycle.failure_stage_hint or "persist",
                )
                lifecycle.finish(
                    outcome="failed",
                    reason=lifecycle.failure_reason_hint or "unavailable",
                    failure_stage=lifecycle.failure_stage_hint or "persist",
                    cancelled=False,
                )
                raise
            except asyncio.CancelledError:
                lifecycle.finish(
                    outcome="cancelled", reason="cancelled", cancelled=True
                )
                raise
            except Exception as exc:
                lifecycle.finish(
                    outcome="failed",
                    reason=lifecycle.failure_reason_hint
                    or _chat_failure_reason(exc, persistence_code="operation_failed"),
                    failure_stage=_chat_failure_stage(exc, lifecycle),
                    cancelled=False,
                )
                raise

    async def _renew_lease(self, claim: Claim) -> bool:
        try:
            async with asyncio.timeout(_LEASE_RENEW_TIMEOUT_SECONDS):
                return await self._store.renew_lease(claim)
        except TimeoutError as exc:
            raise ChatUnavailable from exc

    async def _tool_session(
        self,
        claim: Claim,
        *,
        conversation_context: tuple[PermissionConversationEntry, ...] = (),
    ) -> ChatToolSession | None:
        if self._tool_service is None:
            return None
        owner_id = claim.owner_id or self._owner_id
        principal = Principal(
            owner_id=owner_id,
            session_id=None,
            mode=self._principal_mode,
            authenticated=self._principal_mode == "enforce",
            role="owner",
            source="agent",
        )

        async def revalidate_principal() -> Principal:
            try:
                await self._renew_lease(claim)
            except ChatUnavailable:
                raise ToolError("principal_changed", 409) from None
            return principal

        try:
            return await build_chat_tool_session(
                self._tool_service,
                owner_id,
                principal=principal,
                correlation_id=claim.turn.trace_id,
                job_id=claim.turn.id,
                mcp_manager=self._mcp_manager,
                widget_engine=self._widget_engine,
                result_allowlists=self._result_allowlists,
                revalidate_principal=revalidate_principal,
                manifest=self._manifest,
                tool_classes=self._tool_classes,
                temporary=claim.temporary,
                permission_filter=self._turn_permission_filter(),
                conversation_context=conversation_context,
            )
        except Exception:  # noqa: BLE001 - catalog failure falls back to no tools.
            logger.warning(
                "chat_tool_catalog_failed trace_id=%s job_id=%s",
                claim.turn.trace_id,
                claim.turn.id,
            )
            return None

    def _chat_content_trace(self, claim: Claim) -> dict[str, str]:
        return {
            "trace_id": str(claim.turn.trace_id),
            "turn_id": str(claim.turn.id),
            "job_id": str(claim.turn.id),
            "request_id": str(claim.request_id),
        }

    def _capture_chat_content(
        self,
        claim: Claim,
        payload: dict[str, Any],
        *,
        dedup_key: str | None = None,
    ) -> bool:
        try:
            return self._content_policy.capture(
                ContentCategory.CHAT_LOGGING,
                payload,
                ephemeral=claim.ephemeral or claim.temporary,
                trace=self._chat_content_trace(claim),
                dedup_key=dedup_key,
            )
        except Exception:  # noqa: BLE001 - capture must never break chat.
            return False

    async def _maintained_reply(
        self,
        claim: Claim,
        *,
        lifecycle: ChatTurnLifecycle | None = None,
    ) -> tuple[str | None, list[tuple[ChatRole, str]], tuple[StoredPart, ...]]:
        captured: list[list[tuple[ChatRole, str]]] = []
        cancelled = False
        lease_lost = False

        async def emit(deltas: tuple[ReplyDelta, ...] | list[ReplyDelta]) -> bool:
            nonlocal cancelled
            for delta in deltas:
                if cancelled or lease_lost:
                    return False
                if delta.field == "chat":
                    accepted = await self._store.delta(claim, delta.text)
                else:
                    publish_voice = getattr(self._store, "voice", None)
                    accepted = (
                        True
                        if publish_voice is None
                        else await publish_voice(claim, delta.text)
                    )
                if not accepted:
                    cancelled = True
                    return False
                if lifecycle is not None:
                    lifecycle.record_delta(delta.field, delta.text)
            return True

        async def publish_delta(delta: ReplyDelta) -> bool:
            return await emit((delta,))

        async def check_cancelled() -> bool:
            nonlocal lease_lost
            if lease_lost:
                raise ChatUnavailable
            try:
                return await self._renew_lease(claim)
            except ChatUnavailable:
                lease_lost = True
                if lifecycle is not None:
                    lifecycle.set_failure_hint(
                        stage="persist", reason="cancel_confirmation_failed"
                    )
                raise

        async def reply() -> tuple[str, tuple[StoredPart, ...]] | None:
            history = await self._store.context(claim)
            captured.append(history)
            attachment_block = await self._attachment_context(claim)
            frame_block = await self._frame_context_block(claim)
            blocks = [block for block in (attachment_block, frame_block) if block]
            context_block = "\n".join(blocks)
            model_history = (
                with_attachment_context(history, context_block)
                if context_block
                else history
            )
            memory_context, memory_ids = await self._memory_context(claim)
            prompt_hash = getattr(self._main, "prompt_hash", "")
            capture = (
                LLMCaptureContext(
                    stream=LLMStreamRef(
                        "conversation",
                        claim.turn.conversation_id,
                        claim.owner_id,
                    ),
                    trace_id=claim.turn.trace_id,
                    turn_id=claim.turn.id,
                    core_prompt_version=claim.core_version,
                    prompt_hash=prompt_hash,
                    character_id=claim.character_id,
                    character_name=claim.character_name,
                    bundle_version=claim.bundle_version,
                    recalled_memory_ids=memory_ids,
                )
                if claim.owner_id is not None
                and not claim.ephemeral
                and not claim.temporary
                and prompt_hash
                else None
            )
            ephemeral = claim.ephemeral or claim.temporary
            capture_chat = self._content_policy.is_allowed(
                ContentCategory.CHAT_LOGGING,
                ephemeral=ephemeral,
            )
            capture_jsonc = self._content_policy.is_allowed(
                ContentCategory.RAW_MODEL_JSONC,
                ephemeral=ephemeral,
            )
            request_text = next(
                (text for role, text in reversed(history) if role == "user"),
                "",
            )
            raw_received: list[str] = []
            captured_dedup_keys: set[str] = set()
            final_captured = False
            pending_final_raw: str | None = None
            pending_final_dedup_key: str | None = None
            attempt_index = 0

            def on_raw_text(text: str) -> None:
                if capture_chat:
                    raw_received.append(text)

            def raw_jsonc_sink(raw_text: str, dedup_key: str | None) -> None:
                if not capture_jsonc:
                    return
                try:
                    self._content_policy.capture(
                        ContentCategory.RAW_MODEL_JSONC,
                        {"raw_model_jsonc": raw_text},
                        ephemeral=ephemeral,
                        trace=self._chat_content_trace(claim),
                        dedup_key=dedup_key,
                    )
                except Exception:  # noqa: BLE001 - capture must never break chat.
                    return

            def on_raw_attempt(raw_text: str, calls: tuple[LLMToolCall, ...]) -> None:
                nonlocal attempt_index
                if not capture_chat:
                    return
                attempt_index += 1
                self._capture_chat_content(
                    claim,
                    {
                        "assistant_response": raw_text,
                        "status": "tool_call",
                        "attempt": attempt_index,
                        "tool_calls": [
                            {
                                "id": call.id,
                                "name": call.name,
                                "arguments": call.arguments,
                            }
                            for call in calls
                        ],
                    },
                    dedup_key=(f"chat_logging.attempt:{claim.turn.id}:{attempt_index}"),
                )

            def on_raw_final(raw_text: str) -> None:
                nonlocal pending_final_raw, pending_final_dedup_key
                if not capture_chat:
                    return
                dedup_key = raw_jsonc_dedup_key()
                if dedup_key is not None:
                    captured_dedup_keys.add(dedup_key)
                pending_final_raw = raw_text
                pending_final_dedup_key = dedup_key

            conversation_context = tuple(
                PermissionConversationEntry(role=role, content=text)
                for role, text in history
                if role in ("user", "assistant")
            )
            tools = await self._tool_session(
                claim, conversation_context=conversation_context
            )
            try:
                result = await self._main.run_turn(
                    claim.request_id,
                    claim.core_version,
                    claim.tone,
                    model_history,
                    publish_delta,
                    system_prompt=claim.system_prompt,
                    personality_expression=claim.personality_expression,
                    memory_context=memory_context,
                    tools=tools,
                    check_cancelled=check_cancelled,
                    capture=capture,
                    on_raw_text=on_raw_text,
                    on_raw_attempt=on_raw_attempt,
                    on_raw_final=on_raw_final,
                    raw_jsonc_sink=raw_jsonc_sink,
                    log_raw_model_jsonc=capture_jsonc,
                    already_captured_dedup_keys=captured_dedup_keys,
                    lifecycle=lifecycle,
                )
            except (LLMProviderError, LLMGatewayBusy, ValueError, ToolLoopError) as exc:
                if capture_chat and not final_captured:
                    self._capture_chat_content(
                        claim,
                        {
                            "user_message": request_text,
                            "assistant_response": "".join(raw_received),
                            "status": "failed",
                            "reason": _reply_failure_code(exc),
                        },
                        dedup_key=f"chat_logging.failed:{claim.turn.id}",
                    )
                raise
            if lease_lost:
                # The lease was lost while the stream drained; never finalize
                # content or widgets for a turn this worker no longer owns.
                raise ChatUnavailable
            if result is None:
                if capture_chat and not final_captured:
                    self._capture_chat_content(
                        claim,
                        {
                            "user_message": request_text,
                            "assistant_response": "".join(raw_received),
                            "status": "cancelled",
                        },
                        dedup_key=f"chat_logging.cancelled:{claim.turn.id}",
                    )
                return None
            if capture_chat and not final_captured:
                completed_raw = (
                    pending_final_raw if pending_final_raw is not None else result.raw
                )
                completed_dedup_key = (
                    pending_final_dedup_key
                    if pending_final_raw is not None
                    else raw_jsonc_dedup_key()
                )
                self._capture_chat_content(
                    claim,
                    {
                        "user_message": request_text,
                        "assistant_response": completed_raw,
                        "status": "completed",
                    },
                    dedup_key=completed_dedup_key,
                )
                final_captured = True
            try:
                parts = await self._render_parts(
                    claim,
                    result.content,
                    prefix_text=result.intermediate_chat,
                    extra_widgets=(
                        tuple(tools.rendered_widgets) if tools is not None else ()
                    ),
                    lifecycle=lifecycle,
                )
            except Exception:
                if lifecycle is not None:
                    lifecycle.set_failure_hint(stage="widget")
                raise
            if lifecycle is not None:
                lifecycle.record_parts(parts)
            return result.intermediate_chat + result.content.chat, parts

        async def renew() -> None:
            nonlocal lease_lost
            while True:
                await asyncio.sleep(self._lease_renew_interval_seconds)
                # Cancellation is enforced by the delta publisher; renewal only
                # extends the lease. Never close/cancel the upstream stream here:
                # drain it to completion so the slot is released only when the
                # provider confirms termination. Cancelling the consumer would
                # poison the slot as consumer_cancelled for providers that
                # cannot confirm remote cancellation.
                try:
                    await self._renew_lease(claim)
                except ChatUnavailable:
                    lease_lost = True
                    if lifecycle is not None:
                        lifecycle.set_failure_hint(
                            stage="persist", reason="cancel_confirmation_failed"
                        )
                    return

        work = _spawn_task(reply(), name="chat-turn-work")
        renewal = _spawn_task(renew(), name="chat-turn-lease-renewal")
        try:
            while not work.done():
                done, _ = await asyncio.wait(
                    (work, renewal), return_when=asyncio.FIRST_COMPLETED
                )
                if renewal in done:
                    # renew() completes only after recording lease loss. Do not
                    # cancel the in-flight stream: let it drain to completion so
                    # the gateway releases the slot normally on stream end.
                    await renewal
                    # Drain errors are superseded by the lease-loss failure.
                    await asyncio.gather(work, return_exceptions=True)
                    break
            if lease_lost:
                raise ChatUnavailable
            result = await work
            history = captured[-1] if captured else []
            if result is None:
                return None, history, ()
            text, parts = result
            return text, history, parts
        finally:
            work.cancel()
            renewal.cancel()
            # Cleanup also closes a cancelled upstream stream (only when the
            # worker itself is cancelled). Gateway alone records its
            # termination/unknown state; this never frees its slot.
            await asyncio.gather(work, renewal, return_exceptions=True)

    async def _render_parts(
        self,
        claim: Claim,
        content: ReplyContent,
        *,
        prefix_text: str = "",
        extra_widgets: tuple[RenderedWidget, ...] = (),
        lifecycle: ChatTurnLifecycle | None = None,
    ) -> tuple[StoredPart, ...]:
        """Validate structured parts and render widgets; failures fall back to text."""
        stored: list[StoredPart] = []
        seen_widgets: set[str] = set()
        if content.parts_error or content.parts is None:
            stored.append(TextPart.model_construct(text=content.chat))
        else:
            validated = validate_reply_parts(
                content.chat, content.parts, content.version
            )
            for part in validated:
                if isinstance(part, TextPart):
                    stored.append(part)
                    continue
                if not isinstance(part, WidgetSpecPart):
                    continue
                try:
                    widget_scope = (
                        lifecycle.widget_span()
                        if lifecycle is not None
                        else nullcontext()
                    )
                    with widget_scope:
                        async with asyncio.timeout(
                            self._widget_engine.timeout_seconds + 1.0
                        ):
                            rendered = await self._widget_engine.render(
                                self._owner_id,
                                WidgetRequest(
                                    mode=part.mode,
                                    widget_id=part.widget_id,
                                    template=part.template,
                                    source=part.source,
                                    data=part.data,
                                ),
                            )
                except (WidgetRenderError, TimeoutError) as exc:
                    code = (
                        exc.code
                        if isinstance(exc, WidgetRenderError)
                        else "render_timeout"
                    )
                    logging.getLogger(__name__).warning(
                        "widget_render_failed trace_id=%s job_id=%s mode=%s code=%s",
                        claim.turn.trace_id,
                        claim.turn.id,
                        part.mode,
                        code,
                    )
                    continue
                except Exception:  # noqa: BLE001 - widget failure must not break chat.
                    logging.getLogger(__name__).warning(
                        "widget_render_failed trace_id=%s job_id=%s mode=%s code=render_failed",
                        claim.turn.trace_id,
                        claim.turn.id,
                        part.mode,
                    )
                    continue
                record = _widget_record(rendered)
                stored.append(record)
                seen_widgets.add(record.part.model_dump_json())
        for rendered in extra_widgets:
            record = _widget_record(rendered)
            key = record.part.model_dump_json()
            if key in seen_widgets:
                continue
            seen_widgets.add(key)
            stored.append(record)
        if not any(isinstance(item, TextPart) for item in stored):
            stored.insert(0, TextPart(text=content.chat))
        if prefix_text:
            if stored and isinstance(stored[0], TextPart):
                stored[0] = TextPart(text=prefix_text + stored[0].text)
            else:
                stored.insert(0, TextPart(text=prefix_text))
        return tuple(stored)

    async def _frame_context_block(self, claim: Claim) -> str:
        """Consume the single-use transient frame analysis for this turn, if any."""
        if self._frame_context is None:
            return ""
        try:
            value = await self._frame_context(claim)
        except Exception:  # noqa: BLE001 - frame resolution must not break chat.
            logger.warning(
                "frame_context_failed trace_id=%s job_id=%s",
                claim.turn.trace_id,
                claim.turn.id,
            )
            return ""
        text, mime = _split_frame_context(value)
        if not text.strip():
            return ""
        cleaned = clean_text(text, DEFAULT_LIMITS.max_extracted_chars)
        if not cleaned.strip():
            return ""
        return build_attachment_context(
            [
                AttachmentContextItem(
                    filename="capture-frame",
                    kind="image",
                    mime=mime,
                    source="vision",
                    content=cleaned,
                )
            ]
        )

    async def _attachment_context(self, claim: Claim) -> str:
        """Build the untrusted attachment data block for the current user turn."""
        loader = getattr(self._store, "attachments_for_turn", None)
        if not callable(loader):
            return ""
        try:
            attachments: list[TurnAttachment] = await loader(claim)
        except ChatUnavailable:
            return ""
        items: list[AttachmentContextItem] = []
        for attachment in attachments:
            if not attachment.consent:
                continue
            if attachment.kind == "image":
                content, note = await self._analyze_image(claim, attachment)
                if content is not None:
                    items.append(
                        AttachmentContextItem(
                            filename=attachment.filename,
                            kind=attachment.kind,
                            mime=attachment.mime,
                            source="vision",
                            content=content,
                        )
                    )
                else:
                    items.append(
                        AttachmentContextItem(
                            filename=attachment.filename,
                            kind=attachment.kind,
                            mime=attachment.mime,
                            source="vision",
                            content=note,
                        )
                    )
                continue
            text = attachment.derived_text
            items.append(
                AttachmentContextItem(
                    filename=attachment.filename,
                    kind=attachment.kind,
                    mime=attachment.mime,
                    source="document",
                    content=text if text and text.strip() else NO_TEXT_NOTE,
                )
            )
        return build_attachment_context(items)

    async def _analyze_image(
        self, claim: Claim, attachment: TurnAttachment
    ) -> tuple[str | None, str]:
        """Send only this image to the independent Vision provider."""
        if (
            self._vision is None
            or not self._vision_model
            or attachment.image_bytes is None
        ):
            return None, VISION_UNAVAILABLE_NOTE
        request_id = uuid5(NAMESPACE_URL, f"pda:vision:{claim.turn.id}:{attachment.id}")
        try:
            result = await self._vision.analyze(
                VisionRequest(
                    model=self._vision_model,
                    image=attachment.image_bytes,
                    mime=attachment.mime,
                    request_id=request_id,
                )
            )
        except Exception as exc:  # noqa: BLE001 - vision failure must not break chat.
            logger.warning(
                "attachment_vision_failed trace_id=%s job_id=%s attachment_id=%s code=%s",
                claim.turn.trace_id,
                claim.turn.id,
                attachment.id,
                getattr(exc, "code", "vision_failed"),
            )
            return None, VISION_FAILED_NOTE
        text = clean_text(result.text, DEFAULT_LIMITS.max_extracted_chars)
        if not text.strip():
            return None, VISION_FAILED_NOTE
        return text, ""

    async def _memory_context(self, claim: Claim) -> tuple[str, tuple[UUID, ...]]:
        """Recall allowed memories; temporary mode honors its recall toggle."""
        if self._memory is None or (
            claim.temporary and not claim.recall_existing_memories
        ):
            return "", ()
        started = time.monotonic()
        try:
            records = await self._memory.search(
                self._owner_id,
                MemoryQuery(limit=5),
                allowed_character_id=claim.character_id,
            )
        except Exception:  # noqa: BLE001 - recall failure must not break chat.
            _observe_memory_recall("failed", started)
            logging.getLogger(__name__).warning(
                "memory_recall_failed trace_id=%s job_id=%s",
                claim.turn.trace_id,
                claim.turn.id,
            )
            return "", ()
        _observe_memory_recall("ok", started)
        memory_ids = tuple(
            record_id
            for record in records
            if isinstance((record_id := getattr(record, "id", None)), UUID)
        )
        return (
            "\n".join(f"- {record.content}" for record in records),
            memory_ids,
        )

    async def _apply_emotion(
        self,
        claim: Claim,
        history: list[tuple[ChatRole, str]],
        reply: str,
    ) -> None:
        if self._emotion is None or claim.persona_id is None:
            return
        user_text = next(
            (text for role, text in reversed(history) if role == "user"), ""
        )
        proposal = self._emotion_role.propose(
            TurnEmotionContext(user_text=user_text, assistant_text=reply)
        )
        event_id = uuid5(NAMESPACE_URL, f"pda:emotion:{claim.turn.id}")
        try:
            outcome = await self._emotion.apply(
                claim.persona_id,
                event_id,
                proposal,
                source="emotion_role",
                context_ref=claim.turn.id,
                temporary=claim.temporary,
                trace_id=claim.turn.trace_id,
            )
        except Exception:  # noqa: BLE001 - emotion failure must not break chat completion.
            logging.getLogger(__name__).warning(
                "emotion_update_failed trace_id=%s job_id=%s",
                claim.turn.trace_id,
                claim.turn.id,
            )
            return
        if claim.temporary:
            # Temporary mode keeps only session-local expression, never durable emotion.
            store_expression = getattr(self._store, "ephemeral_expression", None)
            if callable(store_expression):
                try:
                    await store_expression(
                        claim,
                        outcome.snapshot.expression.model_dump(mode="json"),
                    )
                except Exception:  # noqa: BLE001 - expression is best effort.
                    logging.getLogger(__name__).warning(
                        "temporary_expression_failed trace_id=%s job_id=%s",
                        claim.turn.trace_id,
                        claim.turn.id,
                    )
        if not outcome.applied:
            logging.getLogger(__name__).info(
                "emotion_update_skipped reason=%s trace_id=%s job_id=%s",
                outcome.reason,
                claim.turn.trace_id,
                claim.turn.id,
            )

    async def _apply_memory(
        self,
        claim: Claim,
        history: list[tuple[ChatRole, str]],
        reply: str,
    ) -> None:
        if self._memory is None:
            return
        user_text = next(
            (text for role, text in reversed(history) if role == "user"), ""
        )
        if not user_text.strip():
            return
        context = MemoryTurnContext(
            character_id=claim.character_id,
            conversation_id=claim.turn.conversation_id,
            turn_id=claim.turn.id,
            user_text=user_text,
            assistant_text=reply,
        )
        try:
            proposals = self._memory_role.propose(context)
            for proposal in proposals:
                await self._memory.apply(
                    self._owner_id,
                    proposal,
                    actor="memory_role",
                    origin_character_id=claim.character_id,
                    origin_conversation_id=claim.turn.conversation_id,
                    origin_turn_id=claim.turn.id,
                    temporary=claim.temporary,
                )
        except Exception:  # noqa: BLE001 - memory failure must not break chat completion.
            logging.getLogger(__name__).warning(
                "memory_update_failed trace_id=%s job_id=%s",
                claim.turn.trace_id,
                claim.turn.id,
            )

    async def _apply_personality(
        self,
        claim: Claim,
        history: list[tuple[ChatRole, str]],
        reply: str,
    ) -> None:
        if (
            self._personality is None
            or claim.character_id is None
            or claim.persona_id is None
        ):
            return
        user_text = next(
            (text for role, text in reversed(history) if role == "user"), ""
        )
        if not user_text.strip():
            return
        context = PersonalityExperienceContext(
            turn_id=claim.turn.id,
            conversation_id=claim.turn.conversation_id,
            user_text=user_text,
            assistant_text=reply,
            status="completed",
            temporary=claim.temporary,
            context="general",
        )
        proposal = self._personality_role.propose(user_text, reply)
        event_id = uuid5(NAMESPACE_URL, f"pda:personality:{claim.turn.id}")
        try:
            outcome = await self._personality.experience(
                self._owner_id,
                claim.character_id,
                event_id,
                proposal,
                context=context,
            )
        except Exception:  # noqa: BLE001 - personality growth must not break chat.
            logging.getLogger(__name__).warning(
                "personality_update_failed trace_id=%s job_id=%s",
                claim.turn.trace_id,
                claim.turn.id,
            )
            return
        if not outcome.applied:
            logging.getLogger(__name__).info(
                "personality_update_skipped reason=%s trace_id=%s job_id=%s",
                outcome.reason,
                claim.turn.trace_id,
                claim.turn.id,
            )
