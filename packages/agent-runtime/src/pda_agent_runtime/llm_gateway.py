import asyncio
import math
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from uuid import UUID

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


@dataclass(slots=True)
class _Slot:
    request_id: UUID
    awaiting_confirmation: bool = False
    confirming: bool = False


class LLMGateway:
    """Own one provider slot on the executor's asyncio event loop.

    The executor shares one gateway across its callers. The stream deadline
    starts when the gateway claims the slot and applies to the full stream.
    """

    def __init__(self, provider: LLMProvider, *, timeout_seconds: float) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("The LLM timeout must be finite and positive")
        self._provider = provider
        self._timeout_seconds = timeout_seconds
        self._slot: _Slot | None = None

    @property
    def active_request_id(self) -> UUID | None:
        return self._slot.request_id if self._slot else None

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        """Stream one request or raise LLMGatewayBusy before provider I/O."""
        if self._slot is not None:
            raise LLMGatewayBusy("The previous LLM request still holds the slot")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout_seconds
        slot = _Slot(request.request_id)
        self._slot = slot
        ended = False
        received_delta = False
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

                    if event.request_id != slot.request_id:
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
            if ended:
                self._slot = None
            else:
                slot.awaiting_confirmation = True

        yield event

    async def confirm_termination(self, request_id: UUID) -> CancelResult:
        """Retry provider cancellation for the request whose outcome is unknown."""
        slot = self._slot
        if (
            slot is None
            or slot.request_id != request_id
            or not slot.awaiting_confirmation
            or slot.confirming
        ):
            return CancelResult.UNCONFIRMED

        slot.confirming = True
        try:
            async with asyncio.timeout(self._timeout_seconds):
                result = await self._provider.cancel(request_id)
        except TimeoutError, LLMTimeout:
            return CancelResult.UNCONFIRMED
        finally:
            slot.confirming = False

        if result is CancelResult.CONFIRMED:
            self._slot = None
        return result
