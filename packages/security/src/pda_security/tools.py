"""Server-owned tool definitions and immutable policy (FR-01/12/16)."""

import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

type Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolArguments(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    resource_id: Identifier


class Effect(StrEnum):
    SERVER_READ = "server_read"
    SERVER_WRITE = "server_write"
    EMAIL_READ = "email_read"
    EMAIL_WRITE = "email_write"
    PAYMENT = "payment"
    SHELL = "shell"
    DOCKER_SOCKET = "docker_socket"
    CALENDAR_READ = "calendar_read"
    CALENDAR_WRITE = "calendar_write"
    TASK_READ = "task_read"
    TASK_WRITE = "task_write"
    TASK_DELETE = "task_delete"
    REMINDER_WRITE = "reminder_write"
    DOCUMENT_READ = "document_read"
    DOCUMENT_WRITE = "document_write"
    SMART_HOME_READ = "smart_home_read"
    SMART_HOME_WRITE = "smart_home_write"
    MESSAGE_SEND = "message_send"


class ToolDefinition(Model):
    tool_id: Identifier
    effect: Effect
    argument_type: type[ToolArguments]
    roles: frozenset[str] = frozenset()
    resources: frozenset[str] = frozenset()
    revision: int = Field(default=1, gt=0)
    reviewed: bool = False
    transport: Literal["native", "mcp"] = "native"
    mail_read_state_preserved: bool = False

    def fingerprint(self) -> str:
        return content_hash(
            {
                "id": self.tool_id,
                "effect": self.effect,
                "revision": self.revision,
                "roles": sorted(self.roles),
                "resources": sorted(self.resources),
                "reviewed": self.reviewed,
                "transport": self.transport,
                "mail_read_state_preserved": self.mail_read_state_preserved,
                "schema": self.argument_type.model_json_schema(),
            }
        )


class Principal(Model):
    owner_id: UUID
    session_id: UUID | None
    mode: Literal["enforce", "disabled"]
    authenticated: bool
    role: str = "owner"
    source: Literal["user", "agent"] = "user"


class Trace(Model):
    correlation_id: UUID
    request_id: UUID
    job_id: UUID


@dataclass(frozen=True)
class RegisteredTool:
    definition: ToolDefinition
    invoke: Callable[[ToolArguments, Trace], Awaitable[dict[str, JsonValue]]]


class ToolRegistry:
    def __init__(self, tools: Sequence[RegisteredTool] = ()) -> None:
        entries = {item.definition.tool_id: item for item in tools}
        if len(entries) != len(tools):
            raise ValueError("Duplicate tool IDs")
        self.tools: Mapping[str, RegisteredTool] = MappingProxyType(entries)


class ToolError(RuntimeError):
    def __init__(self, code: str, status: int = 403) -> None:
        super().__init__(code)
        self.code, self.status = code, status


class ToolUnavailable(ToolError):
    def __init__(self) -> None:
        super().__init__("tool_storage_unavailable", 503)


IMMUTABLE_DENY = frozenset(
    {
        Effect.SERVER_WRITE,
        Effect.EMAIL_WRITE,
        Effect.PAYMENT,
        Effect.SHELL,
        Effect.DOCKER_SOCKET,
    }
)
CONFIRM = frozenset({Effect.TASK_DELETE, Effect.DOCUMENT_WRITE, Effect.MESSAGE_SEND})
AUTO_ALLOW = frozenset(
    {
        Effect.SERVER_READ,
        Effect.EMAIL_READ,
        Effect.CALENDAR_READ,
        Effect.TASK_READ,
        Effect.TASK_WRITE,
        Effect.REMINDER_WRITE,
        Effect.DOCUMENT_READ,
        Effect.SMART_HOME_READ,
    }
)


class Policy:
    def __init__(self, version: int = 1) -> None:
        if version < 1:
            raise ValueError("Invalid policy version")
        self.version = version

    def evaluate(
        self, definition: ToolDefinition, arguments: ToolArguments, principal: Principal
    ) -> Literal["allow", "confirm"]:
        if definition.effect in IMMUTABLE_DENY:
            raise ToolError("immutable_deny")
        if not definition.reviewed or principal.role not in definition.roles:
            raise ToolError("tool_scope_denied")
        if arguments.resource_id not in definition.resources:
            raise ToolError("resource_scope_denied")
        if definition.effect == Effect.EMAIL_READ and (
            definition.transport != "mcp" or not definition.mail_read_state_preserved
        ):
            raise ToolError("mail_read_state_not_verified")
        if definition.effect == Effect.SMART_HOME_WRITE:
            raise ToolError("device_policy_missing")
        if definition.effect in CONFIRM:
            return "confirm"
        if definition.effect == Effect.CALENDAR_WRITE:
            return (
                "allow"
                if principal.authenticated and principal.source == "user"
                else "confirm"
            )
        if definition.effect in AUTO_ALLOW:
            return "allow"
        raise ToolError("policy_missing")


class ApprovalGrant(Model):
    call_id: UUID
    approval_token: str
    expires_at: float
    authenticated: bool


class ExecutionReceipt(Model):
    call_id: UUID
    status: Literal["succeeded", "unknown"]
    result: dict[str, JsonValue] | None


def canonical(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def content_hash(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


class Approval(Model):
    id: UUID
    expires_at: float
    approved_at: float
    consumed_at: float | None = None


class ToolCall(Model):
    schema_version: Literal[1] = 1
    id: UUID
    principal: Principal
    trace: Trace
    tool_id: Identifier
    resource_id: Identifier
    arguments_hash: str
    definition_hash: str
    policy_version: int
    idempotency_key: UUID
    request_hash: str
    decision: Literal["allow", "confirm"]
    status: Literal[
        "ready", "waiting_approval", "running", "succeeded", "unknown", "blocked"
    ]
    created_at: float
    expires_at: float
    approval: Approval | None = None

    def binding(self) -> dict:
        return self.model_dump(mode="json", exclude={"status", "approval"})


class ToolAudit(Model):
    schema_version: Literal[1] = 1
    event_id: UUID
    call_id: UUID | None
    trace: Trace
    owner_id: UUID
    actor_id: UUID | None
    session_id: UUID | None
    mode: Literal["enforce", "disabled"]
    tool_id: str
    resource_hash: str | None
    arguments_hash: str | None
    policy_version: int
    event: Literal["proposed", "approved", "claimed", "succeeded", "unknown", "denied"]
    code: str
    at: float


class ToolTransaction(BaseModel):
    call: ToolCall
    audit: list[ToolAudit] = Field(default_factory=list)


class ToolStore(Protocol):
    async def create(self, call: ToolCall, audit: ToolAudit) -> ToolCall: ...
    def transaction(self, call_id: UUID, owner_id: UUID): ...
    async def record(self, audit: ToolAudit) -> None: ...


class PrincipalReader(Protocol):
    async def __call__(self, *, revalidate: bool = False) -> Principal: ...


class ApprovalSigner:
    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("Approval key must be 32 random bytes")
        self._key = key

    def token(self, call: ToolCall) -> str:
        if call.approval is None:
            raise ToolError("approval_required", 409)
        payload = {
            "binding": call.binding(),
            "approval": call.approval.model_dump(mode="json", exclude={"consumed_at"}),
        }
        signature = hmac.digest(
            self._key, b"pda.tool-approval.v1\0" + canonical(payload), "sha256"
        ).hex()
        return f"{call.approval.id}.{signature}"

    def verify(self, call: ToolCall, token: str) -> bool:
        return hmac.compare_digest(self.token(call).encode(), token.encode())
