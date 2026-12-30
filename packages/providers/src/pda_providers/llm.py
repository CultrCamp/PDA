from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

from pda_request_queue import RequestQueueFull


@dataclass(frozen=True, slots=True)
class LLMToolDefinition:
    """OpenAI Chat Completions function tool definition."""

    name: str
    description: str = ""
    parameters: dict[str, object] = field(default_factory=dict)
    strict: bool | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("A tool name is required")
        if not isinstance(self.description, str):
            raise ValueError("A tool description must be a string")  # noqa: TRY004
        if not isinstance(self.parameters, dict):
            raise ValueError("Tool parameters must be a JSON schema object")  # noqa: TRY004
        if self.strict is not None and not isinstance(self.strict, bool):
            raise ValueError("Tool strict must be a boolean")


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    """One completed OpenAI function tool call."""

    id: str
    name: str
    arguments: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("A tool call ID is required")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("A tool call name is required")
        if not isinstance(self.arguments, str):
            raise ValueError("Tool call arguments must be a JSON string")  # noqa: TRY004


@dataclass(frozen=True, slots=True)
class LLMNamedToolChoice:
    name: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("A named tool choice requires a tool name")


type LLMToolChoice = Literal["none", "auto", "required"] | LLMNamedToolChoice


@dataclass(frozen=True, slots=True)
class LLMMessage:
    role: Literal["system", "user", "assistant", "tool"]
    text: str = field(default="", repr=False)
    tool_call_id: str | None = field(default=None, repr=False)
    tool_calls: tuple[LLMToolCall, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if self.role not in {"system", "user", "assistant", "tool"}:
            raise ValueError("Unsupported LLM message role")
        if not isinstance(self.text, str):
            raise ValueError("LLM message content must be a string")  # noqa: TRY004
        if self.role == "tool":
            if not isinstance(self.tool_call_id, str) or not self.tool_call_id.strip():
                raise ValueError("A tool message requires tool_call_id")
            if self.tool_calls:
                raise ValueError("A tool message cannot contain tool_calls")
        else:
            if self.tool_call_id is not None:
                raise ValueError("tool_call_id is only valid for tool messages")
            if self.tool_calls and self.role != "assistant":
                raise ValueError("tool_calls are only valid for assistant messages")


@dataclass(frozen=True, slots=True)
class LLMStreamRef:
    """Optional execution stream reference for debug context capture."""

    kind: Literal["conversation", "agentic_task_run"]
    stream_id: UUID
    owner_id: UUID

    def __post_init__(self) -> None:
        if self.kind not in {"conversation", "agentic_task_run"}:
            raise ValueError("Unsupported LLM stream kind")


@dataclass(frozen=True, slots=True)
class LLMCaptureContext:
    """Metadata attached by the caller when a model request belongs to a stream."""

    stream: LLMStreamRef
    trace_id: UUID
    turn_id: UUID
    core_prompt_version: int
    prompt_hash: str
    character_id: UUID | None = None
    character_name: str | None = None
    bundle_version: int | None = None
    recalled_memory_ids: tuple[UUID, ...] = ()

    def __post_init__(self) -> None:
        if self.core_prompt_version < 1:
            raise ValueError("Core prompt version must be positive")
        if not self.prompt_hash.strip():
            raise ValueError("Prompt hash is required")


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """Use a new request ID for each provider execution attempt."""

    request_id: UUID
    model: str
    messages: tuple[LLMMessage, ...] = field(repr=False)
    tools: tuple[LLMToolDefinition, ...] = ()
    tool_choice: LLMToolChoice | None = None
    parallel_tool_calls: bool | None = None
    capture: LLMCaptureContext | None = None

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("An LLM model ID is required")
        if not self.messages:
            raise ValueError("At least one LLM message is required")
        if self.capture is not None and not isinstance(self.capture, LLMCaptureContext):
            raise ValueError("LLM capture context must be an LLMCaptureContext")
        if not isinstance(self.tools, tuple):
            raise ValueError("LLM tools must be a tuple")  # noqa: TRY004
        tool_names: list[str] = []
        for tool in self.tools:
            if not isinstance(tool, LLMToolDefinition):
                raise ValueError("LLM tools must be tool definitions")  # noqa: TRY004
            if tool.name in tool_names:
                raise ValueError("LLM tool names must be unique")
            tool_names.append(tool.name)
        if (
            self.tool_choice is not None or self.parallel_tool_calls is not None
        ) and not self.tools:
            raise ValueError("tool_choice/parallel_tool_calls require tools")
        if self.tool_choice is not None:
            if isinstance(self.tool_choice, str):
                if self.tool_choice not in {"none", "auto", "required"}:
                    raise ValueError("Unsupported tool_choice")
            elif isinstance(self.tool_choice, LLMNamedToolChoice):
                if self.tool_choice.name not in tool_names:
                    raise ValueError("Named tool_choice must reference a defined tool")
            else:
                raise ValueError("Unsupported tool_choice")
        if self.parallel_tool_calls is not None and not isinstance(
            self.parallel_tool_calls, bool
        ):
            raise ValueError("parallel_tool_calls must be a boolean")


@dataclass(frozen=True, slots=True)
class LLMCapabilities:
    text_models: frozenset[str]
    supports_streaming: bool = True
    supports_remote_cancel: bool = False
    supports_usage_reporting: bool = False


@dataclass(frozen=True, slots=True)
class LLMUsage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    measured: bool = True


@dataclass(frozen=True, slots=True)
class LLMTextDelta:
    request_id: UUID
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class LLMToolCallDelta:
    """One streamed OpenAI tool_calls delta fragment."""

    request_id: UUID
    index: int
    id: str | None = None
    name: str | None = None
    arguments: str = field(default="", repr=False)
    type: Literal["function"] = "function"

    def __post_init__(self) -> None:
        if isinstance(self.index, bool) or not isinstance(self.index, int):
            raise ValueError("Tool call index must be an integer")  # noqa: TRY004
        if self.index < 0:
            raise ValueError("Tool call index must be non-negative")
        if self.id is not None and (
            not isinstance(self.id, str) or not self.id.strip()
        ):
            raise ValueError("Tool call id must be a non-empty string")
        if self.name is not None and (
            not isinstance(self.name, str) or not self.name.strip()
        ):
            raise ValueError("Tool call name must be a non-empty string")
        if not isinstance(self.arguments, str):
            raise ValueError("Tool call arguments must be a string")  # noqa: TRY004
        if self.type != "function":
            raise ValueError("Only function tool calls are supported")


@dataclass(frozen=True, slots=True)
class LLMCompleted:
    request_id: UUID
    usage: LLMUsage | None = None
    remote_id: str | None = None
    finish_reason: str | None = None
    tool_calls: tuple[LLMToolCall, ...] = ()


type LLMEvent = LLMTextDelta | LLMToolCallDelta | LLMCompleted


class CancelResult(StrEnum):
    CONFIRMED = "confirmed"
    UNCONFIRMED = "unconfirmed"


class LLMProviderError(Exception):
    """The stream ended without completing successfully."""


class LLMRequestQueueFull(LLMProviderError, RequestQueueFull):
    """The provider could not admit the request without exceeding its queue."""


class UnsupportedLLMModel(LLMProviderError):
    """The requested model was rejected before execution."""


class LLMAuthenticationError(LLMProviderError):
    """The provider rejected authentication credentials before execution."""


class LLMEndpointBlocked(LLMProviderError):
    """The configured endpoint violated network or SSRF policy."""

    def __init__(self, message: str, *, code: str = "endpoint_blocked") -> None:
        super().__init__(message)
        self.code = code


class LLMRequestActive(LLMProviderError):
    """There is already an active stream for this request ID."""


class LLMRequestCancelled(LLMProviderError):
    """The provider confirmed cancellation."""


class LLMRateLimited(LLMProviderError):
    """The provider rejected the request before execution due to a rate limit."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LLMTimeout(LLMProviderError):
    """A timeout occurred. The remote request may still be executing."""


type LLMErrorOutcome = Literal[
    "rate_limited",
    "unsupported_model",
    "auth_failed",
    "endpoint_blocked",
    "timeout",
    "cancelled",
    "failed",
]


def classify_llm_error(exc: Exception) -> tuple[LLMErrorOutcome, str]:
    """Map an LLM exception to a canonical (outcome, error_code) pair."""
    if isinstance(exc, LLMRequestQueueFull):
        return "failed", exc.code
    if isinstance(exc, LLMRateLimited):
        return "rate_limited", "rate_limited"
    if isinstance(exc, UnsupportedLLMModel):
        return "unsupported_model", "unsupported_model"
    if isinstance(exc, LLMAuthenticationError):
        return "auth_failed", "auth_failed"
    if isinstance(exc, LLMEndpointBlocked):
        return "endpoint_blocked", exc.code
    if isinstance(exc, LLMTimeout):
        return "timeout", "timeout"
    if isinstance(exc, LLMRequestCancelled):
        return "cancelled", "cancelled"
    return "failed", "provider_error"


class LLMProvider(Protocol):
    async def capabilities(self) -> LLMCapabilities: ...

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        """Yield deltas followed by one completion on success.

        A failure after any number of deltas leaves the response incomplete.
        Completion confirms that remote execution ended. Closing the generator
        only closes the local stream. Callers that stop early must close it.
        Adapters must honor local I/O cancellation even if the upstream
        execution cannot be stopped.
        """
        ...

    async def cancel(self, request_id: UUID) -> CancelResult:
        """Confirm only when this attempt has ended and cannot execute later.

        A missing request or closed local connection does not prove this.
        """
        ...


type LLMStreamFactory = Callable[[], AsyncGenerator[LLMEvent]]
type LLMStreamGuard = Callable[[LLMStreamFactory], AsyncGenerator[LLMEvent]]


@runtime_checkable
class QueueAwareLLMProvider(LLMProvider, Protocol):
    def stream_with_guard(
        self, request: LLMRequest, guard: LLMStreamGuard
    ) -> AsyncGenerator[LLMEvent]:
        """Wrap the lazy provider stream after queue admission, before any I/O."""
        ...
