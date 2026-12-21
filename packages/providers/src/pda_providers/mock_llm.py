from collections.abc import AsyncGenerator
from uuid import UUID

from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCompleted,
    LLMEvent,
    LLMRateLimited,
    LLMRequest,
    LLMRequestActive,
    LLMRequestCancelled,
    LLMTextDelta,
    LLMTimeout,
    UnsupportedLLMModel,
)


class MockLLMProvider:
    """Local text adapter that replays deltas and an optional failure."""

    def __init__(
        self,
        *,
        model: str,
        deltas: tuple[str, ...],
        failure: type[LLMRateLimited | LLMTimeout] | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("A mock LLM model ID is required")
        self._capabilities = LLMCapabilities(frozenset({model}))
        self._deltas = deltas
        self._failure = failure
        self._active: dict[UUID, bool] = {}

    async def capabilities(self) -> LLMCapabilities:
        return self._capabilities

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        if request.model not in self._capabilities.text_models:
            raise UnsupportedLLMModel("Model is unavailable for text streaming")
        request_id = request.request_id
        if request_id in self._active:
            raise LLMRequestActive("A stream with this request ID is already active")

        self._active[request_id] = False
        try:
            for text in self._deltas:
                yield LLMTextDelta(request_id, text)
                if self._active[request_id]:
                    raise LLMRequestCancelled("The mock stream was cancelled")

            if self._failure is not None:
                raise self._failure("The mock stream reached its configured failure")
        finally:
            del self._active[request_id]

        yield LLMCompleted(request_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        if request_id not in self._active:
            return CancelResult.UNCONFIRMED
        self._active[request_id] = True
        return CancelResult.CONFIRMED
