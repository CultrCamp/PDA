"""Neutral-context personality calibration through the existing LLM gateway/router."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Protocol
from uuid import UUID, uuid4

from pda_memory.calibration import NEUTRAL_SYSTEM_PROMPT
from pda_providers.llm import (
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMRequestCancelled,
    LLMTextDelta,
)


class _Route(Protocol):
    @property
    def model(self) -> str: ...


class NeutralRouter(Protocol):
    @property
    def primary(self) -> _Route: ...

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]: ...


class NeutralCalibrationCaller:
    """Calls only the neutral prompt through the shared router/gateway (no tools)."""

    def __init__(self, router: NeutralRouter, *, max_chars: int = 16000) -> None:
        self._router = router
        self._max_chars = max_chars

    async def __call__(self, prompt: str) -> str:
        request_id: UUID = uuid4()
        request = LLMRequest(
            request_id,
            self._router.primary.model,
            (
                LLMMessage("system", NEUTRAL_SYSTEM_PROMPT),
                LLMMessage("user", prompt),
            ),
        )
        parts: list[str] = []
        length = 0
        try:
            async with aclosing(self._router.stream(request)) as stream:
                async for event in stream:
                    if isinstance(event, LLMTextDelta):
                        length += len(event.text)
                        if length > self._max_chars:
                            raise LLMProviderError(
                                "Neutral calibration output exceeds the text profile limit"
                            )
                        parts.append(event.text)
                    elif isinstance(event, LLMCompleted):
                        return "".join(parts)
        except LLMRequestCancelled as exc:
            raise LLMProviderError("Neutral calibration was cancelled") from exc
        raise LLMProviderError("Neutral calibration ended before completion")
