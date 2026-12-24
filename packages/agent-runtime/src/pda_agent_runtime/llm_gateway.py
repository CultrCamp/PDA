import asyncio
import math
from collections.abc import AsyncGenerator
from contextlib import aclosing
from uuid import UUID

from pda_agent_runtime.llm_slot import LLMSlotStore, LLMSlotUnavailable, SlotState
from pda_providers.llm import (
    CancelResult,
    LLMAuthenticationError,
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
    LLMTimeout,
    QueueAwareLLMProvider,
    UnsupportedLLMModel,
)


class LLMGatewayBusy(RuntimeError):
    """The scheduler must defer the request while the slot is held."""


class LLMGateway:
    """Submit and reconcile requests through a durable provider slot.

    The stream deadline starts after the gateway claims the slot and applies
    to the full stream. The persisted request survives an uncertain outcome.
    """

    def __init__(
        self, provider: LLMProvider, *, slot_store: LLMSlotStore, timeout_seconds: float
    ) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("The LLM timeout must be finite and positive")
        self._provider = provider
        self._slot_store = slot_store
        self._timeout_seconds = timeout_seconds
        self._stream_request_id: UUID | None = None
        self._stream_epoch: int | None = None

    @property
    def active_request_id(self) -> UUID | None:
        return self._slot_store.request_id()

    def slot_state(self) -> SlotState:
        return self._slot_store.state()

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
        """Stream one request or raise LLMGatewayBusy before provider I/O."""
        if isinstance(self._provider, QueueAwareLLMProvider):
            with self._slot_store.locked() as slot:
                if slot is None or slot.state().lifecycle_state != "idle":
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
        completion: LLMCompleted | None = None
        async with aclosing(stream) as events:
            async for event in events:
                if isinstance(event, LLMCompleted):
                    completion = event
                    break
                yield event
        if completion is not None:
            yield completion

    async def _stream_with_slot(
        self, request: LLMRequest, start: LLMStreamFactory
    ) -> AsyncGenerator[LLMEvent]:
        with self._slot_store.locked() as slot:
            if slot is None:
                raise LLMGatewayBusy("The previous LLM request still holds the slot")
            owner_epoch = slot.claim(request.request_id)
            if owner_epoch is None:
                raise LLMGatewayBusy("The previous LLM request still holds the slot")

            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._timeout_seconds
            ended = False
            received_delta = False
            unknown_reason = "stream_aborted"
            self._stream_request_id = request.request_id
            self._stream_epoch = owner_epoch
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
                            raise
                        except LLMRequestCancelled:
                            ended = True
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
                            break
                        received_delta = True
                        yield event
            finally:
                self._stream_request_id = None
                self._stream_epoch = None
                if ended:
                    slot.release(request.request_id, expected_epoch=owner_epoch)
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
        return await self._cancel(request_id, timeout=min(1.0, self._timeout_seconds))

    async def _cancel(self, request_id: UUID, *, timeout: float) -> CancelResult:
        try:
            async with asyncio.timeout(timeout):
                return await self._provider.cancel(request_id)
        except TimeoutError, LLMTimeout:
            return CancelResult.UNCONFIRMED

    async def confirm_termination(self, request_id: UUID) -> CancelResult:
        """Retry provider cancellation for the request whose outcome is unknown."""
        with self._slot_store.locked() as slot:
            if slot is None:
                return CancelResult.UNCONFIRMED
            current = slot.state()
            if current.request_id != request_id:
                return CancelResult.UNCONFIRMED

            result = await self._cancel(request_id, timeout=self._timeout_seconds)
            if result is CancelResult.CONFIRMED:
                slot.release(request_id, expected_epoch=current.owner_epoch)
            elif current.lifecycle_state == "active":
                slot.mark_unknown(
                    request_id,
                    "unconfirmed_after_restart",
                    expected_epoch=current.owner_epoch,
                )
            return result
