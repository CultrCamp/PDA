"""Context capture contracts shared by the LLM Gateway and persistence.

The capture payload only describes the input sent to the model (messages and
tool definitions) plus non-content metadata such as usage and outcome. Model
output and provider reasoning fields are never part of these contracts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pda_providers.llm import LLMRequest, LLMToolDefinition

type CaptureLocation = Literal["system", "tools", "messages"]
type CaptureKind = Literal[
    "core_prompt",
    "tone",
    "character_card",
    "personality_expression",
    "memory_recall",
    "conversation_history",
    "tool_definition",
    "tool_call",
    "tool_result",
]
type CaptureOutcome = Literal["succeeded", "failed", "cancelled"]
type CaptureStreamKind = Literal["conversation", "agentic_task_run"]
type CaptureStatus = Literal["captured", "missing"]
type CaptureMissingReason = Literal["write_failed", "store_unavailable"]
type CaptureTruncationReason = Literal["step_size_limit"]
type CaptureUnavailableReason = Literal[
    "store_not_configured",
    "database_unavailable",
    "encryption_unavailable",
    "corrupt_payload",
]


class ContextCaptureUnavailable(Exception):
    """The capture store or its encryption keys are unavailable."""

    def __init__(
        self, reason: CaptureUnavailableReason = "database_unavailable"
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = reason


# MainAgent system-message prefixes. Capture classification relies on the same
# constants so the recorded kinds stay aligned with what the model received.
TONE_PREFIX = "Owner-configured speaking style: "
CHARACTER_CARD_PREFIX = (
    "Owner-defined character background and initial personality base"
)
PERSONALITY_EXPRESSION_PREFIX = "Evolved speaking habits from completed conversations"
MEMORY_RECALL_PREFIX = "Existing long-term memories for reference only"


@dataclass(frozen=True, slots=True)
class CaptureComponent:
    location: CaptureLocation
    kind: CaptureKind
    chars: int
    tokens: int
    token_offset: int
    body: object
    token_measured: bool = False
    ref: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class CaptureUsage:
    input_tokens: int
    output_tokens: int
    total_tokens: int
    measured: bool
    pricing_version: int | None = None


@dataclass(frozen=True, slots=True)
class CaptureStepRecord:
    """One model request as observed at the single LLM Gateway boundary."""

    id: UUID
    owner_id: UUID
    stream_kind: CaptureStreamKind
    stream_id: UUID
    turn_id: UUID
    trace_id: UUID
    request_id: UUID
    model: str
    provider_id: UUID | None
    provider_key: str | None
    core_prompt_version: int
    prompt_hash: str
    character_id: UUID | None
    character_name: str | None
    bundle_version: int | None
    outcome: CaptureOutcome
    error_code: str | None
    started_at: datetime
    ended_at: datetime
    usage: CaptureUsage
    components: tuple[CaptureComponent, ...]
    recalled_memory_ids: tuple[UUID, ...] = ()


class ContextCaptureWriter(Protocol):
    """Gateway-facing sink for captured model requests."""

    async def enabled(self, owner_id: UUID) -> bool: ...

    async def record(self, step: CaptureStepRecord) -> None: ...


class ContextCaptureMissingWriter(Protocol):
    """Optional gateway-facing sink for recording a step that was not captured."""

    async def record_missing(
        self, step: CaptureStepRecord, *, reason: CaptureMissingReason
    ) -> None: ...


def estimate_tokens(text: str) -> int:
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, (len(stripped) + 3) // 4)


def _canonical_text(body: object) -> str:
    if isinstance(body, str):
        return body
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def _serialize_tool(tool: LLMToolDefinition) -> dict[str, object]:
    # Mirrors the OpenAI-compatible wire shape (type/function).
    function: dict[str, object] = {
        "name": tool.name,
        "parameters": tool.parameters,
    }
    if tool.description:
        function["description"] = tool.description
    if tool.strict is not None:
        function["strict"] = tool.strict
    return {"type": "function", "function": function}


def _system_kind(text: str) -> CaptureKind:
    if text.startswith(TONE_PREFIX):
        return "tone"
    if text.startswith(CHARACTER_CARD_PREFIX):
        return "character_card"
    if text.startswith(PERSONALITY_EXPRESSION_PREFIX):
        return "personality_expression"
    if text.startswith(MEMORY_RECALL_PREFIX):
        return "memory_recall"
    return "core_prompt"


def build_capture_components(
    request: LLMRequest, *, turn_id: UUID
) -> tuple[CaptureComponent, ...]:
    """Flatten the model input in wire order: messages, then tool definitions.

    Empty pieces are not included because they were not sent to the model.
    """
    raw: list[tuple[CaptureLocation, CaptureKind, object, dict[str, object]]] = []
    for index, message in enumerate(request.messages):
        ref: dict[str, object] = {"turn_id": str(turn_id), "message_index": index}
        if message.role == "system":
            if not message.text:
                continue
            raw.append(("system", _system_kind(message.text), message.text, ref))
        elif message.role == "tool":
            raw.append(
                (
                    "messages",
                    "tool_result",
                    message.text,
                    {**ref, "tool_call_id": message.tool_call_id},
                )
            )
        elif message.role == "assistant" and message.tool_calls:
            if message.text:
                raw.append(("messages", "conversation_history", message.text, ref))
            for call in message.tool_calls:
                body = {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                raw.append(
                    (
                        "messages",
                        "tool_call",
                        body,
                        {**ref, "tool_call_id": call.id},
                    )
                )
        else:
            if not message.text:
                continue
            raw.append(("messages", "conversation_history", message.text, ref))

    for index, tool in enumerate(request.tools):
        raw.append(
            (
                "tools",
                "tool_definition",
                _serialize_tool(tool),
                {"turn_id": str(turn_id), "tool_index": index},
            )
        )

    components: list[CaptureComponent] = []
    offset = 0
    for location, kind, body, ref in raw:
        text = _canonical_text(body)
        tokens = estimate_tokens(text)
        components.append(
            CaptureComponent(
                location=location,
                kind=kind,
                chars=len(text),
                tokens=tokens,
                token_offset=offset,
                body=body,
                ref=ref,
            )
        )
        offset += tokens
    return tuple(components)
