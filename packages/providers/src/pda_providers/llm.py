from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

from pda_request_queue import RequestQueueFull


@dataclass(frozen=True, slots=True)
class LLMMessage:
    role: Literal["system", "user", "assistant"]
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """Use a new request ID for each provider execution attempt."""

    request_id: UUID
    model: str
    messages: tuple[LLMMessage, ...] = field(repr=False)

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("An LLM model ID is required")
        if not self.messages:
            raise ValueError("At least one LLM message is required")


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
class LLMCompleted:
    request_id: UUID
    usage: LLMUsage | None = None
    remote_id: str | None = None


type LLMEvent = LLMTextDelta | LLMCompleted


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


class LLMRequestActive(LLMProviderError):
    """There is already an active stream for this request ID."""


class LLMRequestCancelled(LLMProviderError):
    """The provider confirmed cancellation."""


class LLMRateLimited(LLMProviderError):
    """The provider rejected the request before execution due to a rate limit."""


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
        return "endpoint_blocked", "endpoint_blocked"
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
