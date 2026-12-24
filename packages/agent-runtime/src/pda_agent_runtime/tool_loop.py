"""Tool-calling loop contracts and streamed tool-call reassembly (FR-06/11)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from pda_providers.llm import LLMToolCall, LLMToolCallDelta, LLMToolDefinition


class ToolLoopError(RuntimeError):
    """A non-recoverable tool-loop failure with an explicit turn error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ToolCallAssemblyError(ValueError):
    """Streamed tool-call deltas were incomplete or inconsistent."""


@dataclass(slots=True)
class _PartialToolCall:
    id: str | None = None
    name: str | None = None
    arguments: list[str] = field(default_factory=list)


class ToolCallAssembler:
    """Assemble streamed OpenAI tool-call deltas by index and validate them."""

    def __init__(self) -> None:
        self._calls: dict[int, _PartialToolCall] = {}

    def feed(self, delta: LLMToolCallDelta) -> None:
        state = self._calls.setdefault(delta.index, _PartialToolCall())
        if delta.id is not None:
            if state.id is not None and state.id != delta.id:
                raise ToolCallAssemblyError("tool_call_id_changed")
            state.id = delta.id
        if delta.name is not None:
            if state.name is not None and state.name != delta.name:
                raise ToolCallAssemblyError("tool_call_name_changed")
            state.name = delta.name
        state.arguments.append(delta.arguments)

    def finish(
        self,
        completed: tuple[LLMToolCall, ...],
        finish_reason: str | None,
    ) -> tuple[LLMToolCall, ...]:
        if finish_reason == "length" and (self._calls or completed):
            raise ToolCallAssemblyError("tool_call_truncated")
        if not self._calls:
            calls = tuple(completed)
        else:
            indices = sorted(self._calls)
            if indices != list(range(len(indices))):
                raise ToolCallAssemblyError("tool_call_index_gap")
            assembled: list[LLMToolCall] = []
            for index in indices:
                state = self._calls[index]
                if state.id is None or state.name is None:
                    raise ToolCallAssemblyError("tool_call_incomplete")
                try:
                    assembled.append(
                        LLMToolCall(
                            id=state.id,
                            name=state.name,
                            arguments="".join(state.arguments),
                        )
                    )
                except ValueError as exc:
                    raise ToolCallAssemblyError("tool_call_invalid") from exc
            calls = tuple(assembled)
            if completed and completed != calls:
                raise ToolCallAssemblyError("tool_call_mismatch")
        if finish_reason == "tool_calls" and not calls:
            raise ToolCallAssemblyError("tool_call_missing")
        return calls


class ToolSession(Protocol):
    """Per-turn server tool catalog and policy-wrapped executor."""

    @property
    def definitions(self) -> tuple[LLMToolDefinition, ...]: ...

    async def execute(self, call: LLMToolCall, *, request_id: UUID) -> str:
        """Execute one model tool call and return bounded model-facing content."""
        ...
