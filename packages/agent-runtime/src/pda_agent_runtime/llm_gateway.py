import asyncio
import logging
import math
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pda_agent_runtime.llm_slot import (
    SLOT_CANCEL_CONFIRMED_EVENT,
    SLOT_CANCEL_REQUESTED_EVENT,
    SLOT_CANCEL_RESULT_EVENT,
    SLOT_TERMINATION_CONFIRMED_EVENT,
    SLOT_WAIT_EVENT,
    LLMSlotStore,
    LLMSlotUnavailable,
    SlotState,
    emit_slot_event,
)
from pda_logging.timing import elapsed_ms
from pda_providers.capture import (
    CaptureComponent,
    CaptureMissingReason,
    CaptureOutcome,
    CaptureStepRecord,
    CaptureUsage,
    ContextCaptureUnavailable,
    ContextCaptureWriter,
    build_capture_components,
    estimate_tokens,
)
from pda_providers.llm import (
    CancelResult,
    LLMAuthenticationError,
    LLMCaptureContext,
    LLMCompleted,
    LLMEndpointBlocked,
    LLMEvent,
    LLMProvider,
    LLMProviderError,
    LLMRateLimited,
    LLMRequest,
    LLMRequestCancelled,
    LLMRequestQueueFull,
    LLMStreamFactory,
    LLMTextDelta,
    LLMTimeout,
    LLMToolCallDelta,
    QueueAwareLLMProvider,
    UnsupportedLLMModel,
    classify_llm_error,
)

logger = logging.getLogger(__name__)
CAPTURE_CHECK_TIMEOUT_SECONDS = 1.0
CAPTURE_WRITE_TIMEOUT_SECONDS = 2.0
CAPTURE_MISSING_WRITE_RESERVE_SECONDS = 0.5
_monotonic = time.monotonic


class LLMGatewayBusy(RuntimeError):
    """The scheduler must defer the request while the slot is held."""


def _current_owner_epoch(slot_store: LLMSlotStore) -> int:
    """Read the current slot epoch for contention diagnostics without failing."""
    try:
        return slot_store.state().owner_epoch
    except Exception:  # noqa: BLE001 - diagnostics must never change busy handling
        return 0


def _current_lifecycle_state(slot_store: LLMSlotStore) -> str:
    """Read the current slot lifecycle for diagnostics without failing."""
    try:
        return slot_store.state().lifecycle_state
    except Exception:  # noqa: BLE001 - diagnostics must never change busy handling
        return "unknown"


def _safe_capture_code(exc: BaseException) -> str:
    if isinstance(exc, ContextCaptureUnavailable):
        return exc.reason
    return type(exc).__name__


def _capture_usage(
    components: tuple[CaptureComponent, ...],
    completion: LLMCompleted | None,
    received_chunks: list[str],
) -> CaptureUsage:
    if completion is not None and completion.usage is not None:
        usage = completion.usage
        if (
            usage.prompt_tokens is not None
            or usage.completion_tokens is not None
            or usage.total_tokens is not None
        ):
            prompt = usage.prompt_tokens or 0
            completion_tokens = usage.completion_tokens or 0
            total = (
                usage.total_tokens
                if usage.total_tokens is not None
                else prompt + completion_tokens
            )
            return CaptureUsage(
                input_tokens=prompt,
                output_tokens=completion_tokens,
                total_tokens=total,
                measured=usage.measured,
            )
    prompt_estimate = sum(component.tokens for component in components)
    output_estimate = estimate_tokens("".join(received_chunks))
    return CaptureUsage(
        input_tokens=prompt_estimate,
        output_tokens=output_estimate,
        total_tokens=prompt_estimate + output_estimate,
        measured=False,
    )


class LLMGateway:
    """Submit and reconcile requests through a durable provider slot.

    The stream deadline starts after the gateway claims the slot and applies
    to the full stream. The persisted request survives an uncertain outcome.
    """

    def __init__(
        self,
        provider: LLMProvider,
        *,
        slot_store: LLMSlotStore,
        timeout_seconds: float,
        capture: ContextCaptureWriter | None = None,
        provider_id: UUID | None = None,
        provider_key: str | None = None,
    ) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("The LLM timeout must be finite and positive")
        self._provider = provider
        self._slot_store = slot_store
        self._timeout_seconds = timeout_seconds
        self._capture = capture
        self._provider_id = provider_id
        self._provider_key = provider_key
        self._stream_request_id: UUID | None = None
        self._stream_epoch: int | None = None
        self._stream_acquired_at: float | None = None

    @property
    def active_request_id(self) -> UUID | None:
        return self._slot_store.request_id()

    def slot_state(self) -> SlotState:
        return self._slot_store.state()

    def _stream_elapsed_ms(self) -> int:
        started = self._stream_acquired_at
        if started is None:
            return 0
        return elapsed_ms(started, _monotonic())

    def operator_release(
        self,
        request_id: UUID,
        *,
        expected_epoch: int,
        reason: str,
    ) -> SlotState:
        if self._stream_request_id == request_id:
            raise LLMSlotUnavailable(
                "Cannot operator-release a slot owned by an active local stream"
            )
        return self._slot_store.operator_release(
            request_id, expected_epoch=expected_epoch, reason=reason
        )

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        """Stream one request or raise LLMGatewayBusy before provider I/O.

        Context capture happens once after the request ends and after the
        provider slot has been released. Capture failures never affect the
        model stream or the single-slot contract.
        """
        capture = request.capture
        capture_expected = capture is not None and self._capture is not None
        capture_missing_reason: CaptureMissingReason | None = None
        started_at = datetime.now(UTC)
        if capture_expected and capture is not None and self._capture is not None:
            try:
                async with asyncio.timeout(CAPTURE_CHECK_TIMEOUT_SECONDS):
                    capture_enabled = await self._capture.enabled(
                        capture.stream.owner_id
                    )
            except Exception as exc:  # noqa: BLE001 - capture must never block chat.
                logger.warning(
                    "context_capture_unavailable code=%s",
                    _safe_capture_code(exc),
                )
                capture_missing_reason = "store_unavailable"
            else:
                if not capture_enabled:
                    capture_expected = False
        outcome: CaptureOutcome = "succeeded"
        error_code: str | None = None
        completion: LLMCompleted | None = None
        received_chunks: list[str] = []
        try:
            if isinstance(self._provider, QueueAwareLLMProvider):
                wait_started = _monotonic()
                with self._slot_store.locked() as slot:
                    if slot is None:
                        current_state = _current_lifecycle_state(self._slot_store)
                        emit_slot_event(
                            SLOT_WAIT_EVENT,
                            request_id=request.request_id,
                            owner_epoch=_current_owner_epoch(self._slot_store),
                            reason="lock_contended",
                            duration_ms=elapsed_ms(wait_started, _monotonic()),
                            previous_state=current_state,
                            new_state=current_state,
                            outcome="wait",
                        )
                        raise LLMGatewayBusy(
                            "The previous LLM request still holds the slot"
                        )
                    state = slot.state()
                    if state.lifecycle_state != "idle":
                        emit_slot_event(
                            SLOT_WAIT_EVENT,
                            request_id=request.request_id,
                            owner_epoch=state.owner_epoch,
                            reason="slot_not_idle",
                            duration_ms=elapsed_ms(wait_started, _monotonic()),
                            previous_state=state.lifecycle_state,
                            new_state=state.lifecycle_state,
                            outcome="wait",
                        )
                        raise LLMGatewayBusy(
                            "The previous LLM request still holds the slot"
                        )
                stream = self._provider.stream_with_guard(
                    request, lambda start: self._stream_with_slot(request, start)
                )
            else:
                stream = self._stream_with_slot(
                    request, lambda: self._provider.stream(request)
                )
            async with aclosing(stream) as events:
                async for event in events:
                    if isinstance(event, LLMCompleted):
                        completion = event
                        break
                    if isinstance(event, LLMTextDelta):
                        received_chunks.append(event.text)
                    elif isinstance(event, LLMToolCallDelta):
                        received_chunks.append(event.arguments)
                    yield event
        except LLMGatewayBusy:
            # Nothing reached the provider, so there is no model input to capture.
            capture_expected = False
            capture_missing_reason = None
            raise
        except LLMRequestCancelled, asyncio.CancelledError, GeneratorExit:
            outcome, error_code = "cancelled", "cancelled"
            raise
        except LLMProviderError as exc:
            classified, error_code = classify_llm_error(exc)
            outcome = "cancelled" if classified == "cancelled" else "failed"
            raise
        except Exception:
            outcome, error_code = "failed", "failed"
            raise
        finally:
            if capture_expected and capture is not None and self._capture is not None:
                await self._record_capture(
                    request,
                    capture,
                    started_at=started_at,
                    completion=completion,
                    outcome=outcome,
                    error_code=error_code,
                    received_chunks=received_chunks,
                    unavailable_reason=capture_missing_reason,
                )
        if completion is not None:
            yield completion

    async def _record_capture(
        self,
        request: LLMRequest,
        capture: LLMCaptureContext,
        *,
        started_at: datetime,
        completion: LLMCompleted | None,
        outcome: CaptureOutcome,
        error_code: str | None,
        received_chunks: list[str],
        unavailable_reason: CaptureMissingReason | None = None,
    ) -> None:
        assert self._capture is not None
        try:
            components = build_capture_components(request, turn_id=capture.turn_id)
            step = CaptureStepRecord(
                id=uuid4(),
                owner_id=capture.stream.owner_id,
                stream_kind=capture.stream.kind,
                stream_id=capture.stream.stream_id,
                turn_id=capture.turn_id,
                trace_id=capture.trace_id,
                request_id=request.request_id,
                model=request.model,
                provider_id=self._provider_id,
                provider_key=self._provider_key,
                core_prompt_version=capture.core_prompt_version,
                prompt_hash=capture.prompt_hash,
                character_id=capture.character_id,
                character_name=capture.character_name,
                bundle_version=capture.bundle_version,
                outcome=outcome,
                error_code=error_code,
                started_at=started_at,
                ended_at=datetime.now(UTC),
                usage=_capture_usage(components, completion, received_chunks),
                components=components,
                recalled_memory_ids=capture.recalled_memory_ids,
            )
        except Exception as exc:  # noqa: BLE001 - capture is best effort debug data.
            logger.warning(
                "context_capture_write_failed code=%s",
                _safe_capture_code(exc),
            )
            return
        if unavailable_reason is not None:
            await self._write_missing(
                step,
                reason=unavailable_reason,
                timeout=CAPTURE_WRITE_TIMEOUT_SECONDS,
            )
            return
        try:
            async with asyncio.timeout(
                CAPTURE_WRITE_TIMEOUT_SECONDS - CAPTURE_MISSING_WRITE_RESERVE_SECONDS
            ):
                await self._capture.record(step)
        except Exception as exc:  # noqa: BLE001 - capture is best effort debug data.
            logger.warning(
                "context_capture_write_failed code=%s",
                _safe_capture_code(exc),
            )
            reason: CaptureMissingReason = (
                "store_unavailable"
                if isinstance(exc, ContextCaptureUnavailable)
                else "write_failed"
            )
            await self._write_missing(
                step,
                reason=reason,
                timeout=CAPTURE_MISSING_WRITE_RESERVE_SECONDS,
            )

    async def _write_missing(
        self,
        step: CaptureStepRecord,
        *,
        reason: CaptureMissingReason,
        timeout: float,
    ) -> None:
        if self._capture is None:
            return
        record_missing = getattr(self._capture, "record_missing", None)
        if not callable(record_missing):
            return
        try:
            async with asyncio.timeout(timeout):
                await record_missing(step, reason=reason)
        except Exception as exc:  # noqa: BLE001 - capture is best effort debug data.
            logger.warning(
                "context_capture_missing_write_failed code=%s",
                _safe_capture_code(exc),
            )

    async def _stream_with_slot(
        self, request: LLMRequest, start: LLMStreamFactory
    ) -> AsyncGenerator[LLMEvent]:
        wait_started = _monotonic()
        with self._slot_store.locked() as slot:
            if slot is None:
                current_state = _current_lifecycle_state(self._slot_store)
                emit_slot_event(
                    SLOT_WAIT_EVENT,
                    request_id=request.request_id,
                    owner_epoch=_current_owner_epoch(self._slot_store),
                    reason="lock_contended",
                    duration_ms=elapsed_ms(wait_started, _monotonic()),
                    previous_state=current_state,
                    new_state=current_state,
                    outcome="wait",
                )
                raise LLMGatewayBusy("The previous LLM request still holds the slot")
            owner_epoch = slot.claim(request.request_id)
            if owner_epoch is None:
                current = slot.state()
                emit_slot_event(
                    SLOT_WAIT_EVENT,
                    request_id=request.request_id,
                    owner_epoch=current.owner_epoch,
                    reason="slot_not_idle",
                    duration_ms=elapsed_ms(wait_started, _monotonic()),
                    previous_state=current.lifecycle_state,
                    new_state=current.lifecycle_state,
                    outcome="wait",
                )
                raise LLMGatewayBusy("The previous LLM request still holds the slot")

            acquired_at = _monotonic()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._timeout_seconds
            ended = False
            ended_reason = "completed"
            received_delta = False
            unknown_reason = "stream_aborted"
            self._stream_request_id = request.request_id
            self._stream_epoch = owner_epoch
            self._stream_acquired_at = acquired_at
            try:
                async with aclosing(start()) as upstream:
                    while True:
                        if loop.time() >= deadline:
                            unknown_reason = "timeout"
                            raise LLMTimeout("The LLM stream exceeded its deadline")
                        try:
                            async with asyncio.timeout_at(deadline):
                                event = await anext(upstream)
                        except (
                            UnsupportedLLMModel,
                            LLMRateLimited,
                            LLMAuthenticationError,
                            LLMEndpointBlocked,
                            LLMRequestQueueFull,
                        ):
                            ended = not received_delta
                            unknown_reason = "partial_failure"
                            ended_reason = "rejected_before_delta"
                            raise
                        except LLMRequestCancelled:
                            ended = True
                            ended_reason = "request_cancelled"
                            raise
                        except LLMTimeout:
                            unknown_reason = "timeout"
                            raise
                        except TimeoutError as exc:
                            unknown_reason = "timeout"
                            raise LLMTimeout("The LLM stream timed out") from exc
                        except StopAsyncIteration:
                            unknown_reason = "incomplete_stream"
                            raise LLMProviderError(
                                "The LLM stream ended without completion"
                            ) from None
                        except asyncio.CancelledError:
                            unknown_reason = "consumer_cancelled"
                            raise
                        except LLMProviderError:
                            if not received_delta:
                                # The provider rejected/failed before emitting
                                # any delta, so no remote generation is known
                                # to be alive and the slot can be released.
                                ended = True
                                ended_reason = "provider_error"
                            unknown_reason = "provider_error"
                            raise

                        if event.request_id != request.request_id:
                            unknown_reason = "mismatched_event"
                            raise LLMProviderError(
                                "The LLM event belongs to a different request"
                            )
                        ended = isinstance(event, LLMCompleted)
                        if loop.time() >= deadline:
                            ended = False
                            unknown_reason = "timeout"
                            raise LLMTimeout("The LLM stream exceeded its deadline")
                        if ended:
                            ended_reason = "completed"
                            break
                        received_delta = True
                        yield event
            finally:
                self._stream_request_id = None
                self._stream_epoch = None
                self._stream_acquired_at = None
                if ended:
                    slot.release(
                        request.request_id,
                        expected_epoch=owner_epoch,
                        reason=ended_reason,
                    )
                else:
                    slot.mark_unknown(
                        request.request_id,
                        unknown_reason,
                        expected_epoch=owner_epoch,
                    )

        yield event

    async def cancel_active(self, request_id: UUID) -> CancelResult:
        """Cancel an owned stream while leaving slot release to its lifecycle."""
        if self._stream_request_id != request_id:
            return CancelResult.UNCONFIRMED
        owner_epoch = self._stream_epoch if self._stream_epoch is not None else 0
        current_state = _current_lifecycle_state(self._slot_store)
        emit_slot_event(
            SLOT_CANCEL_REQUESTED_EVENT,
            request_id=request_id,
            owner_epoch=owner_epoch,
            reason="local_cancel_requested",
            duration_ms=self._stream_elapsed_ms(),
            previous_state=current_state,
            new_state=current_state,
            outcome="requested",
        )
        result = await self._cancel(
            request_id, timeout=min(1.0, self._timeout_seconds)
        )
        confirmed = result is CancelResult.CONFIRMED
        emit_slot_event(
            SLOT_CANCEL_RESULT_EVENT,
            request_id=request_id,
            owner_epoch=owner_epoch,
            reason=(
                "remote_cancel_confirmed"
                if confirmed
                else "remote_cancel_unconfirmed"
            ),
            duration_ms=self._stream_elapsed_ms(),
            previous_state=current_state,
            new_state=current_state,
            outcome="confirmed" if confirmed else "unconfirmed",
        )
        if confirmed:
            emit_slot_event(
                SLOT_CANCEL_CONFIRMED_EVENT,
                request_id=request_id,
                owner_epoch=owner_epoch,
                reason="remote_cancel_confirmed",
                duration_ms=self._stream_elapsed_ms(),
                previous_state=current_state,
                new_state=current_state,
                outcome="confirmed",
            )
        return result

    async def _cancel(self, request_id: UUID, *, timeout: float) -> CancelResult:
        try:
            async with asyncio.timeout(timeout):
                return await self._provider.cancel(request_id)
        except TimeoutError, LLMTimeout:
            return CancelResult.UNCONFIRMED

    async def confirm_termination(self, request_id: UUID) -> CancelResult:
        """Retry provider cancellation for the request whose outcome is unknown."""
        started = _monotonic()
        with self._slot_store.locked() as slot:
            if slot is None:
                current_state = _current_lifecycle_state(self._slot_store)
                emit_slot_event(
                    SLOT_WAIT_EVENT,
                    request_id=request_id,
                    owner_epoch=_current_owner_epoch(self._slot_store),
                    reason="lock_contended",
                    duration_ms=elapsed_ms(started, _monotonic()),
                    previous_state=current_state,
                    new_state=current_state,
                    outcome="wait",
                )
                return CancelResult.UNCONFIRMED
            current = slot.state()
            if current.request_id != request_id:
                return CancelResult.UNCONFIRMED

            result = await self._cancel(request_id, timeout=self._timeout_seconds)
            duration_ms = elapsed_ms(started, _monotonic())
            if result is CancelResult.CONFIRMED:
                emit_slot_event(
                    SLOT_CANCEL_CONFIRMED_EVENT,
                    request_id=request_id,
                    owner_epoch=current.owner_epoch,
                    reason="remote_cancel_confirmed",
                    duration_ms=duration_ms,
                    previous_state=current.lifecycle_state,
                    new_state=current.lifecycle_state,
                    outcome="confirmed",
                )
                emit_slot_event(
                    SLOT_TERMINATION_CONFIRMED_EVENT,
                    request_id=request_id,
                    owner_epoch=current.owner_epoch,
                    reason="termination_confirmed",
                    duration_ms=duration_ms,
                    previous_state=current.lifecycle_state,
                    new_state=current.lifecycle_state,
                    outcome="confirmed",
                )
                slot.release(
                    request_id,
                    expected_epoch=current.owner_epoch,
                    reason="termination_confirmed",
                )
            elif current.lifecycle_state == "active":
                slot.mark_unknown(
                    request_id,
                    "unconfirmed_after_restart",
                    expected_epoch=current.owner_epoch,
                )
            return result
