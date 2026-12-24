from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pda_agent_runtime.llm_slot import SlotState
from pda_agent_runtime.reply_format import (
    ReplyContent,
    ReplyDelta,
    ReplyStreamParser,
)
from pda_agent_runtime.tool_loop import (
    ToolCallAssembler,
    ToolCallAssemblyError,
    ToolLoopError,
    ToolSession,
)
from pda_providers.llm import (
    CancelResult,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMRequestCancelled,
    LLMTextDelta,
    LLMToolCallDelta,
)

DEFAULT_MAX_MODEL_STEPS = 4
DEFAULT_MAX_TOOL_CALLS = 8
MAX_REPLY_CHARS = 16000


class LLMGatewayLike(Protocol):
    @property
    def active_request_id(self) -> UUID | None: ...

    def slot_state(self) -> SlotState: ...

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]: ...

    async def cancel_active(self, request_id: UUID) -> CancelResult: ...

    async def confirm_termination(self, request_id: UUID) -> CancelResult: ...


@dataclass(frozen=True, slots=True)
class MainTurnResult:
    """Final parsed content plus visible text from earlier tool-call steps."""

    content: ReplyContent
    raw: str
    intermediate_chat: str = ""
    intermediate_voice: str = ""


class MainAgent:
    def __init__(
        self,
        gateway: LLMGatewayLike,
        model: str,
        *,
        max_model_steps: int = DEFAULT_MAX_MODEL_STEPS,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    ) -> None:
        if max_model_steps < 1:
            raise ValueError("max_model_steps must be positive")
        if max_tool_calls < 0:
            raise ValueError("max_tool_calls must be non-negative")
        self.gateway = gateway
        self._model = model
        self._max_model_steps = max_model_steps
        self._max_tool_calls = max_tool_calls
        self._core = (
            files("pda_agent_runtime.persona")
            .joinpath("main-v1.md")
            .read_text(encoding="utf-8")
        )

    def _messages(
        self,
        core_version: int,
        tone: str,
        history: list[tuple[Literal["user", "assistant"], str]],
        *,
        system_prompt: str,
        personality_expression: str,
        memory_context: str,
    ) -> list[LLMMessage]:
        if core_version != 1:
            raise ValueError("Unsupported Main core version")
        return [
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
        ]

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
        """Single-attempt raw text reply kept for existing direct callers."""
        messages = self._messages(
            core_version,
            tone,
            history,
            system_prompt=system_prompt,
            personality_expression=personality_expression,
            memory_context=memory_context,
        )
        request = LLMRequest(request_id, self._model, tuple(messages))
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
                        if received_length > MAX_REPLY_CHARS:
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

    async def run_turn(
        self,
        request_id: UUID,
        core_version: int,
        tone: str,
        history: list[tuple[Literal["user", "assistant"], str]],
        publish_delta: Callable[[ReplyDelta], Awaitable[bool]],
        *,
        system_prompt: str = "",
        personality_expression: str = "",
        memory_context: str = "",
        tools: ToolSession | None = None,
        check_cancelled: Callable[[], Awaitable[bool]] | None = None,
    ) -> MainTurnResult | None:
        """Run one Main turn, including a bounded tool-calling loop.

        Each model attempt uses a new request ID while the caller keeps the
        turn's trace/job correlation. Text deltas are parsed per attempt and
        published through ``publish_delta``; tool-call deltas never reach the
        chat stream.
        """
        messages = self._messages(
            core_version,
            tone,
            history,
            system_prompt=system_prompt,
            personality_expression=personality_expression,
            memory_context=memory_context,
        )
        definitions = tools.definitions if tools is not None else ()
        intermediate_chat: list[str] = []
        intermediate_voice: list[str] = []
        executed_tool_calls = 0

        for step in range(self._max_model_steps):
            attempt_request_id = request_id if step == 0 else uuid4()
            request = LLMRequest(
                attempt_request_id,
                self._model,
                tuple(messages),
                tools=definitions,
            )
            parser = ReplyStreamParser()
            assembler = ToolCallAssembler()
            raw_parts: list[str] = []
            received_length = 0
            cancelled = False
            completion: LLMCompleted | None = None

            async def publish_parser_deltas(deltas: list[ReplyDelta]) -> bool:
                nonlocal cancelled
                for delta in deltas:
                    if cancelled:
                        return False
                    if not await publish_delta(delta):
                        cancelled = True
                        return False
                return True

            try:
                async with aclosing(self.gateway.stream(request)) as stream:
                    async for event in stream:
                        if isinstance(event, LLMTextDelta):
                            if cancelled:
                                continue
                            received_length += len(event.text)
                            if received_length > MAX_REPLY_CHARS:
                                raise LLMProviderError(
                                    "Reply exceeds the text profile limit"
                                )
                            raw_parts.append(event.text)
                            await publish_parser_deltas(parser.feed(event.text))
                        elif isinstance(event, LLMToolCallDelta):
                            if cancelled:
                                continue
                            try:
                                assembler.feed(event)
                            except ToolCallAssemblyError as exc:
                                raise ToolLoopError("malformed_tool_call") from exc
                        elif isinstance(event, LLMCompleted):
                            completion = event
                            break
            except LLMRequestCancelled:
                return None

            if completion is None:
                raise LLMProviderError("Reply ended before completion")
            if cancelled:
                return None

            try:
                calls = assembler.finish(
                    completion.tool_calls, completion.finish_reason
                )
            except ToolCallAssemblyError as exc:
                raise ToolLoopError("malformed_tool_call") from exc

            raw = "".join(raw_parts)

            if calls:
                finish = parser.finish()
                if not await publish_parser_deltas(list(finish.deltas)):
                    return None
                if finish.content.chat:
                    intermediate_chat.append(finish.content.chat)
                if finish.content.voice:
                    intermediate_voice.append(finish.content.voice)
                if step + 1 >= self._max_model_steps:
                    raise ToolLoopError("model_step_limit_exceeded")
                if check_cancelled is not None and await check_cancelled():
                    return None
                if tools is None:
                    raise ToolLoopError("malformed_tool_call")
                messages.append(
                    LLMMessage(
                        "assistant",
                        raw,
                        tool_calls=tuple(calls),
                    )
                )
                for call in calls:
                    if executed_tool_calls >= self._max_tool_calls:
                        raise ToolLoopError("tool_call_limit_exceeded")
                    if check_cancelled is not None and await check_cancelled():
                        return None
                    content = await tools.execute(call, request_id=attempt_request_id)
                    executed_tool_calls += 1
                    messages.append(LLMMessage("tool", content, tool_call_id=call.id))
                continue

            if not raw.strip():
                raise LLMProviderError("Reply did not contain text")
            finish = parser.finish()
            if not await publish_parser_deltas(list(finish.deltas)):
                return None
            return MainTurnResult(
                content=finish.content,
                raw=raw,
                intermediate_chat="".join(intermediate_chat),
                intermediate_voice="".join(intermediate_voice),
            )

        raise ToolLoopError("model_step_limit_exceeded")
