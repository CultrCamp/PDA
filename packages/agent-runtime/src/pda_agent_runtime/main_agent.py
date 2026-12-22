from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from importlib.resources import files
from typing import Literal, Protocol
from uuid import UUID

from pda_agent_runtime.llm_slot import SlotState
from pda_providers.llm import (
    CancelResult,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMRequestCancelled,
    LLMTextDelta,
)


class LLMGatewayLike(Protocol):
    @property
    def active_request_id(self) -> UUID | None: ...

    def slot_state(self) -> SlotState: ...

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]: ...

    async def cancel_active(self, request_id: UUID) -> CancelResult: ...

    async def confirm_termination(self, request_id: UUID) -> CancelResult: ...


class MainAgent:
    def __init__(self, gateway: LLMGatewayLike, model: str) -> None:
        self.gateway = gateway
        self._model = model
        self._core = (
            files("pda_agent_runtime.persona")
            .joinpath("main-v1.md")
            .read_text(encoding="utf-8")
        )

    async def reply(
        self,
        request_id: UUID,
        core_version: int,
        tone: str,
        history: list[tuple[Literal["user", "assistant"], str]],
        publish_delta: Callable[[str], Awaitable[bool]],
        *,
        system_prompt: str = "",
        personality_expression: str = "",
        memory_context: str = "",
    ) -> str | None:
        if core_version != 1:
            raise ValueError("Unsupported Main core version")
        request = LLMRequest(
            request_id,
            self._model,
            (
                LLMMessage("system", self._core),
                LLMMessage("system", f"Owner-configured speaking style: {tone}"),
                *(
                    (
                        LLMMessage(
                            "system",
                            "Owner-defined character background and initial personality base (portrayal only; does not alter authorization or server policy):\n"
                            + system_prompt,
                        ),
                    )
                    if system_prompt
                    else ()
                ),
                *(
                    (
                        LLMMessage(
                            "system",
                            "Evolved speaking habits from completed conversations (portrayal only; does not alter authorization or server policy):\n"
                            + personality_expression,
                        ),
                    )
                    if personality_expression
                    else ()
                ),
                *(
                    (
                        LLMMessage(
                            "system",
                            "Existing long-term memories for reference only (a temporary conversation neither learns nor persists them; portrayal only; does not alter authorization or server policy):\n"
                            + memory_context,
                        ),
                    )
                    if memory_context
                    else ()
                ),
                *(LLMMessage(role, text) for role, text in history),
            ),
        )
        parts: list[str] = []
        received_length = 0
        cancelled = False
        try:
            async with aclosing(self.gateway.stream(request)) as stream:
                async for event in stream:
                    if isinstance(event, LLMTextDelta):
                        if cancelled:
                            continue
                        received_length += len(event.text)
                        if received_length > 16000:
                            raise LLMProviderError(
                                "Reply exceeds the text profile limit"
                            )
                        if await publish_delta(event.text):
                            parts.append(event.text)
                        else:
                            # Stop emitting deltas immediately, but keep draining
                            # the stream. The provider only confirms termination
                            # when the stream ends; closing it locally would leave
                            # the durable LLM slot unknown and wedge later turns.
                            cancelled = True
                    elif isinstance(event, LLMCompleted):
                        if cancelled:
                            return None
                        reply = "".join(parts)
                        if not reply.strip():
                            raise LLMProviderError("Reply did not contain text")
                        return reply
        except LLMRequestCancelled:
            return None
        raise LLMProviderError("Reply ended before completion")
