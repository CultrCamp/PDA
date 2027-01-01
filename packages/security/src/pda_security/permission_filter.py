"""Server-owned MCP permission filter contract (FR-11/FR-16, ADR-050)."""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

PERMISSION_FILTER_DENIED = "permission_filter_denied"
PERMISSION_FILTER_INVALID = "permission_filter_invalid"
PERMISSION_FILTER_UNAVAILABLE = "permission_filter_unavailable"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


type PermissionRole = Literal["user", "assistant", "tool"]


class PermissionConversationEntry(_Model):
    """One conversation item passed to the filter as untrusted evaluation data."""

    role: PermissionRole
    content: str


class MCPPermissionRequest(_Model):
    """Input for one permission filter evaluation of a user MCP tool call.

    ``current_turn_start`` optionally marks the index in ``conversation_context``
    where the current turn's user message starts, so the request builder can keep
    the current user message and this turn's tool calls/results when trimming.
    """

    conversation_context: tuple[PermissionConversationEntry, ...]
    tool_name: str
    description: str
    input_schema: dict[str, Any]
    arguments: dict[str, Any]
    current_turn_start: int | None = None


class MCPPermissionVerdict(_Model):
    """Validated filter decision; only ``approved is True`` allows execution."""

    approved: bool
    # ADR-050: empty ``reason`` is a validation failure, not a denial.
    reason: str = Field(min_length=1)
    filter_version: str = ""
    usage: object | None = None

    @property
    def error_code(self) -> str | None:
        return None if self.approved else PERMISSION_FILTER_DENIED


class PermissionFilterError(RuntimeError):
    """Base error for a fail-closed permission filter failure."""

    code: str

    def __init__(self, code: str, message: str | None = None) -> None:
        self.code = code
        super().__init__(message or code)


class PermissionFilterInvalid(PermissionFilterError):
    """The filter output did not match the strict ``{approved, reason}`` contract."""

    code = PERMISSION_FILTER_INVALID

    def __init__(self, message: str | None = None) -> None:
        super().__init__(PERMISSION_FILTER_INVALID, message)


class PermissionFilterUnavailable(PermissionFilterError):
    """The filter could not run (LLM missing, gateway busy, provider error, timeout)."""

    code = PERMISSION_FILTER_UNAVAILABLE

    def __init__(self, message: str | None = None) -> None:
        super().__init__(PERMISSION_FILTER_UNAVAILABLE, message)


class MCPPermissionFilter(Protocol):
    """Server-owned filter evaluated before user-registered MCP tool execution."""

    @property
    def filter_version(self) -> str: ...

    async def __call__(self, request: MCPPermissionRequest) -> MCPPermissionVerdict: ...


__all__ = [
    "PERMISSION_FILTER_DENIED",
    "PERMISSION_FILTER_INVALID",
    "PERMISSION_FILTER_UNAVAILABLE",
    "MCPPermissionFilter",
    "MCPPermissionRequest",
    "MCPPermissionVerdict",
    "PermissionConversationEntry",
    "PermissionFilterError",
    "PermissionFilterInvalid",
    "PermissionFilterUnavailable",
    "PermissionRole",
]
