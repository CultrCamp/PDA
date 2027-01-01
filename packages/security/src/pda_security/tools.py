"""Server-owned tool definitions and immutable policy (FR-01/12/16)."""

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    model_validator,
)

type Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
]

_IDENTIFIER = TypeAdapter(Identifier)


def valid_identifier(value: str) -> bool:
    """Return True when ``value`` satisfies the server Identifier contract."""
    try:
        _IDENTIFIER.validate_python(value)
    except ValidationError:
        return False
    return True


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolArguments(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    resource_id: Identifier


class Effect(StrEnum):
    SERVER_READ = "server_read"
    KNOWLEDGE_READ = "knowledge_read"
    WEB_SEARCH = "web_search"
    WEATHER_READ = "weather_read"
    SERVER_WRITE = "server_write"
    EMAIL_READ = "email_read"
    EMAIL_WRITE = "email_write"
    EMAIL_DELETE = "email_delete"
    EMAIL_MOVE = "email_move"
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
    USER_MCP = "user_mcp"


class ToolDefinition(Model):
    tool_id: Identifier
    effect: Effect
    argument_type: type[ToolArguments]
    roles: frozenset[str] = frozenset()
    resources: frozenset[str] = frozenset()
    revision: int = Field(default=1, gt=0)
    enabled: bool = True
    transport: Literal["native", "mcp"] = "native"
    mail_read_state_preserved: bool = False
    # ADR-016: widget policy/audit may use its own namespace while sharing the manager.
    audit_namespace: Literal["tool", "widget"] = "tool"
    # MCP tool schema fingerprint; omitted for definitions without external schema.
    schema_hash: str | None = None
    # Validated MCP inputSchema used for model-facing parameters and argument validation.
    input_schema: dict[str, object] | None = None

    def fingerprint(self) -> str:
        material: dict[str, object] = {
            "id": self.tool_id,
            "effect": self.effect,
            "revision": self.revision,
            "roles": sorted(self.roles),
            "resources": sorted(self.resources),
            "enabled": self.enabled,
            "transport": self.transport,
            "mail_read_state_preserved": self.mail_read_state_preserved,
            "audit_namespace": self.audit_namespace,
            "schema": self.argument_type.model_json_schema(),
        }
        if self.schema_hash is not None:
            material["schema_hash"] = self.schema_hash
        if self.input_schema is not None:
            material["input_schema"] = self.input_schema
        return content_hash(material)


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
    invoke: Callable[[ToolArguments, Trace], Awaitable[JsonValue]]
    # Model-facing description. MCP descriptions are untrusted external data.
    description: str = ""
    revalidate: Callable[[], Awaitable[None]] | None = None


class ToolRegistry:
    def __init__(self, tools: Sequence[RegisteredTool] = ()) -> None:
        entries = {item.definition.tool_id: item for item in tools}
        if len(entries) != len(tools):
            raise ValueError("Duplicate tool IDs")
        self.tools: Mapping[str, RegisteredTool] = MappingProxyType(entries)


class ToolError(RuntimeError):
    def __init__(
        self,
        code: str,
        status: int = 403,
        *,
        reason: str | None = None,
        filter_metadata: dict[str, JsonValue] | None = None,
    ) -> None:
        super().__init__(code)
        self.code, self.status = code, status
        self.reason = reason
        self.filter_metadata = filter_metadata


class ToolUnavailable(ToolError):
    def __init__(self) -> None:
        super().__init__("tool_storage_unavailable", 503)


class ToolOutputInvalid(ToolError):
    """The tool returned a result that failed its outputSchema validation."""

    def __init__(self) -> None:
        super().__init__("tool_output_invalid", 502)


class ToolInputRequired(ToolError):
    """The MCP server requested additional input (MRTR); do not auto-retry."""

    def __init__(self) -> None:
        super().__init__("tool_input_required", 409)


def unavailable_tool_error(exc: Exception) -> ToolError:
    """Classify an unavailable-store failure as an actionable tool error."""
    if type(exc).__name__ == "IntegrationUnavailable":
        return ToolError("integration_unavailable", 503)
    return ToolError("tool_unavailable", 503)


# ADR-017: technical errors report cause and remedy instead of approval waits.
# The work-order list is covered plus additional codes the ToolService can raise,
# so every ToolError surfaces an actionable Korean message.
TOOL_ERROR_MESSAGES: dict[str, str] = {
    "immutable_deny": "서버 변경, 이메일 삭제·이동, 결제, 셸, Docker 소켓 도구는 정책상 항상 거부됩니다.",
    "mail_account_access_denied": "이 메일 계정의 R/W 설정에서 허용되지 않은 작업입니다. 계정 설정을 확인해 주세요.",
    "mail_policy_read_not_allowed": "이 메일 계정은 읽기가 꺼져 있어 조회·검색·읽음 처리를 할 수 없습니다.",
    "mail_policy_write_not_allowed": "이 메일 계정은 쓰기가 꺼져 있어 발송할 수 없습니다.",
    "mail_account_disabled": "비활성화된 메일 계정입니다.",
    "mail_account_mode_not_supported": "계정 모드에서 지원하지 않는 작업입니다.",
    "mail_recipient_not_allowed": "수신자가 메일 화이트리스트에 없어 발송할 수 없습니다. 화이트리스트를 확인해 주세요.",
    "mail_allowlist_empty": "수신자 화이트리스트가 비어 있어 발송할 수 없습니다. 화이트리스트를 먼저 설정해 주세요.",
    "tool_disabled": "비활성화된 도구입니다. 도구를 활성화한 뒤 다시 시도해 주세요.",
    "tool_scope_denied": "현재 역할로는 이 도구를 사용할 수 없습니다. 서버 도구 범위를 확인해 주세요.",
    "resource_scope_denied": "허용된 리소스 범위를 벗어난 요청입니다. 대상 리소스 범위를 확인해 주세요.",
    "mail_read_state_not_verified": "이메일 조회·읽음 처리는 MCP 도구만 허용됩니다.",
    "tool_arguments_changed": "요청된 인수 또는 리소스가 호출 생성 시점과 다릅니다. 새 호출을 생성해 주세요.",
    "tool_call_expired": "호출 유효 시간이 지났습니다. 새 호출을 생성해 주세요.",
    "tool_call_already_claimed": "이미 실행되었거나 실행 중인 호출입니다. 중복 실행하지 않습니다.",
    "idempotency_conflict": "같은 Idempotency-Key로 다른 요청이 접수되었습니다. 요청 인수를 확인해 주세요.",
    "legacy_approval_record_obsolete": "과거 승인 대기 호출은 더 이상 실행할 수 없습니다. 새 호출을 생성해 주세요.",
    "policy_changed": "도구 정책이 변경되었습니다. 새 호출을 생성해 주세요.",
    "tool_definition_changed": "도구 정의가 변경되었습니다. 새 호출을 생성해 주세요.",
    "integration_changed": "MCP 통합 설정이 변경되었습니다. 새 호출을 생성해 주세요.",
    "integration_unavailable": "MCP 통합 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "tool_unavailable": "도구를 지금 실행할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "transport_unavailable": "MCP 전송 연결을 사용할 수 없습니다. 통합 상태를 확인해 주세요.",
    "cwd_not_allowed": "허용되지 않은 작업 디렉터리입니다. MCP 작업 디렉터리 설정을 확인해 주세요.",
    "command_not_allowed": "허용되지 않은 MCP 명령입니다. 명령 허용 목록을 확인해 주세요.",
    "invalid_arguments": "도구 인수 형식이 올바르지 않습니다. 인수 스키마를 확인해 주세요.",
    "tool_schema_invalid": "MCP 도구 스키마가 올바르지 않아 사용할 수 없습니다.",
    "tool_output_invalid": "도구 출력이 MCP outputSchema와 맞지 않아 결과를 사용할 수 없습니다. 자동으로 다시 실행하지 않습니다.",
    "tool_input_required": "도구가 추가 입력을 요구해 자동으로 실행하지 않았습니다. 새 호출을 만들어 입력을 제공해 주세요.",
    "unknown_tool": "등록되지 않은 도구입니다. 도구 ID를 확인해 주세요.",
    "tool_storage_unavailable": "도구 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "tool_call_missing": "요청한 도구 호출을 찾을 수 없습니다.",
    "principal_changed": "인증 상태가 변경되었습니다. 다시 인증한 뒤 시도해 주세요.",
    "policy_missing": "이 도구 효과에 대한 정책이 없습니다.",
    "tool_call_state_conflict": "도구 호출 상태가 실행 완료 처리와 충돌합니다.",
    "tool_timeout": "도구 실행 시간이 초과되었습니다. 결과가 불명확하므로 자동으로 다시 실행하지 않습니다.",
    "tool_adapter_failed": "도구 연동에서 오류가 발생했습니다. 결과가 불명확하므로 자동으로 다시 실행하지 않습니다.",
    "permission_filter_denied": "권한 필터가 이 사용자 등록 MCP 도구 호출을 허용하지 않았습니다. 요청 내용과 권한 범위를 확인해 주세요.",
    "permission_filter_invalid": "권한 필터의 판정 형식이 올바르지 않아 사용자 등록 MCP 도구 호출을 진행하지 않았습니다. 잠시 후 다시 시도해 주세요.",
    "permission_filter_unavailable": "권한 필터를 실행할 수 없어 사용자 등록 MCP 도구 호출을 진행하지 않았습니다. 잠시 후 다시 시도해 주세요.",
    "tool_outcome_unknown": "이전 도구 실행 결과가 불명확합니다. 자동으로 다시 실행하지 않습니다.",
    "malformed_tool_call": "모델이 형식이 잘못되거나 잘린 도구 호출을 반환했습니다.",
    "model_step_limit_exceeded": "도구 호출 단계가 허용 한도를 초과했습니다.",
    "tool_call_limit_exceeded": "도구 호출 횟수가 허용 한도를 초과했습니다.",
}
TOOL_ERROR_FALLBACK = "도구 정책 또는 실행 상태를 확인해 주세요."


# ADR-021: mail send is allowed only through account R/W + allowlist checks in the
# policy layer; mail delete/move and server/ops changes remain immutable denies.
IMMUTABLE_DENY = frozenset(
    {
        Effect.SERVER_WRITE,
        Effect.EMAIL_DELETE,
        Effect.EMAIL_MOVE,
        Effect.PAYMENT,
        Effect.SHELL,
        Effect.DOCKER_SOCKET,
    }
)
ALLOW = frozenset(
    {
        Effect.SERVER_READ,
        Effect.KNOWLEDGE_READ,
        Effect.WEB_SEARCH,
        Effect.WEATHER_READ,
        Effect.EMAIL_READ,
        Effect.EMAIL_WRITE,
        Effect.CALENDAR_READ,
        Effect.CALENDAR_WRITE,
        Effect.TASK_READ,
        Effect.TASK_WRITE,
        Effect.TASK_DELETE,
        Effect.REMINDER_WRITE,
        Effect.DOCUMENT_READ,
        Effect.DOCUMENT_WRITE,
        Effect.SMART_HOME_READ,
        Effect.SMART_HOME_WRITE,
        Effect.MESSAGE_SEND,
        Effect.USER_MCP,
    }
)


class MailSendPolicy(Protocol):
    """Usage-path check for mail send: account R/W, enabled state, and allowlist."""

    async def authorize_send(
        self,
        principal: Principal,
        definition: ToolDefinition,
        arguments: ToolArguments,
    ) -> None: ...


class Policy:
    def __init__(self, version: int = 1) -> None:
        if version < 1:
            raise ValueError("Invalid policy version")
        self.version = version

    def evaluate(
        self, definition: ToolDefinition, arguments: ToolArguments, principal: Principal
    ) -> Literal["allow"]:
        if definition.effect in IMMUTABLE_DENY:
            raise ToolError("immutable_deny")
        if not definition.enabled:
            raise ToolError("tool_disabled", 403)
        if principal.role not in definition.roles:
            raise ToolError("tool_scope_denied")
        if arguments.resource_id not in definition.resources:
            raise ToolError("resource_scope_denied")
        # ADR-021: mail read/search and explicit mark-read are MCP-only; account
        # R/W and the recipient allowlist are enforced by the mail policy layer.
        if definition.effect == Effect.EMAIL_READ and definition.transport != "mcp":
            raise ToolError("mail_read_state_not_verified")
        if definition.effect in ALLOW:
            return "allow"
        raise ToolError("policy_missing")

    async def evaluate_async(
        self,
        definition: ToolDefinition,
        arguments: ToolArguments,
        principal: Principal,
        *,
        mail_send: MailSendPolicy | None = None,
    ) -> Literal["allow"]:
        """Same decision as ``evaluate`` plus usage-path checks that need stored state."""
        decision = self.evaluate(definition, arguments, principal)
        if definition.effect == Effect.EMAIL_WRITE:
            if mail_send is None:
                raise ToolError("mail_account_access_denied")
            await mail_send.authorize_send(principal, definition, arguments)
        return decision


class ExecutionReceipt(Model):
    call_id: UUID
    status: Literal["succeeded", "unknown"]
    result: JsonValue | None
    error_code: str | None = None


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


class PermissionFilterRecord(Model):
    """Persisted permission filter decision; no reason or usage is stored."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    decision: Literal["approved", "denied"]
    filter_version: str


class ToolCall(Model):
    """Tool call state. New calls are schema v2; v1 records remain readable."""

    schema_version: Literal[1, 2] = 2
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
    decision: Literal["allow"] = "allow"
    status: Literal[
        "ready", "running", "succeeded", "unknown", "blocked", "waiting_approval"
    ] = "ready"
    created_at: float
    expires_at: float
    permission_filter: PermissionFilterRecord | None = None

    @property
    def legacy_obsolete(self) -> bool:
        return self.status == "waiting_approval"

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy(cls, value: object) -> object:
        if not isinstance(value, Mapping):
            return value
        data = dict(value)
        version = data.get("schema_version", 2)
        if version != 1:
            return data
        # v1 approval fields are obsolete: drop them so stored JSONB still
        # parses, while preserving idempotency_key, request_hash and status.
        data.pop("approval", None)
        if data.get("decision") == "confirm":
            data["decision"] = "allow"
        return data

    @model_validator(mode="after")
    def _waiting_approval_is_legacy_only(self) -> ToolCall:
        # New v2 calls are always ready; only v1 records may still say
        # waiting_approval and they are refused at execute().
        if self.status == "waiting_approval" and self.schema_version != 1:
            raise ValueError("waiting_approval is only valid in schema_version 1")
        return self

    def binding(self) -> dict:
        return self.model_dump(mode="json", exclude={"status"})


class ToolAudit(Model):
    schema_version: Literal[1, 2] = 2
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
    event: Literal["proposed", "claimed", "succeeded", "unknown", "denied", "approved"]
    code: str
    at: float
    # ADR-016: widget audit uses its own namespace; existing records default to tool.
    namespace: Literal["tool", "widget"] = "tool"
    # Backward-compatible principal attribution; legacy records default to owner/user.
    role: str = "owner"
    source: Literal["user", "agent"] = "user"
    # Optional sanitized audit details (hashes, usage, outcome codes; no raw data).
    metadata: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def _approved_only_in_legacy(self) -> ToolAudit:
        # v1 approve() logged "approved"; v2 records must never use it.
        if self.event == "approved" and self.schema_version != 1:
            raise ValueError("approved event is only valid in schema_version 1")
        return self


class ToolTransaction(BaseModel):
    call: ToolCall
    audit: list[ToolAudit] = Field(default_factory=list)


class ToolStore(Protocol):
    async def create(self, call: ToolCall, audit: ToolAudit) -> ToolCall: ...
    def transaction(self, call_id: UUID, owner_id: UUID): ...
    async def record(self, audit: ToolAudit) -> None: ...


class PrincipalReader(Protocol):
    async def __call__(self, *, revalidate: bool = False) -> Principal: ...
