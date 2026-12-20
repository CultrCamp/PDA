import asyncio
import math
from collections.abc import AsyncGenerator
from contextlib import aclosing
from uuid import UUID

from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_providers.llm import (
    CancelResult,
    LLMCompleted,
    LLMEvent,
    LLMProvider,
    LLMProviderError,
    LLMRateLimited,
    LLMRequest,
    LLMRequestCancelled,
    LLMTimeout,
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

    @property
    def active_request_id(self) -> UUID | None:
        return self._slot_store.request_id()

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        """Stream one request or raise LLMGatewayBusy before provider I/O."""
        with self._slot_store.locked() as slot:
            if slot is None or not slot.claim(request.request_id):
                raise LLMGatewayBusy("The previous LLM request still holds the slot")

            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._timeout_seconds
            ended = False
            received_delta = False
            self._stream_request_id = request.request_id
            try:
                async with aclosing(self._provider.stream(request)) as upstream:
                    while True:
                        if loop.time() >= deadline:
                            raise LLMTimeout("The LLM stream exceeded its deadline")
                        try:
                            async with asyncio.timeout_at(deadline):
                                event = await anext(upstream)
                        except UnsupportedLLMModel, LLMRateLimited:
                            ended = not received_delta
                            raise
                        except LLMRequestCancelled:
                            ended = True
                            raise
                        except TimeoutError as exc:
                            raise LLMTimeout("The LLM stream timed out") from exc
                        except StopAsyncIteration:
                            raise LLMProviderError(
                                "The LLM stream ended without completion"
                            ) from None

                        if event.request_id != request.request_id:
                            raise LLMProviderError(
                                "The LLM event belongs to a different request"
                            )
                        ended = isinstance(event, LLMCompleted)
                        if loop.time() >= deadline:
                            raise LLMTimeout("The LLM stream exceeded its deadline")
                        if ended:
                            break
                        received_delta = True
                        yield event
            finally:
                self._stream_request_id = None
                if ended:
                    slot.release(request.request_id)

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
            if slot is None or slot.request_id() != request_id:
                return CancelResult.UNCONFIRMED

            result = await self._cancel(request_id, timeout=self._timeout_seconds)
            if result is CancelResult.CONFIRMED:
                slot.release(request_id)
            return result
