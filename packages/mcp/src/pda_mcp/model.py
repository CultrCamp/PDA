"""MCP integration, tool and widget models (ADR-016, ADR-015, FR-11)."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Protocol
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    field_validator,
    model_validator,
)

from pda_security.tools import Effect

type Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
]
type Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
type WidgetId = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
]

_HOST_PATTERN = re.compile(r"^[A-Za-z0-9.-]+$")
_HEADER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_QUERY_PARAM_PATTERN = re.compile(r"^[A-Za-z0-9._~-]+$")
_MAX_TEMPLATE_BYTES = 65536
_MAX_GUIDELINE_BYTES = 16384
_MAX_SCHEMA_BYTES = 32768

MAX_TOOL_DESCRIPTION_CHARS = 2048
MAX_TOOL_SCHEMA_HASH_CHARS = 128
MAX_PROMPTS_COUNT = 200
MAX_RESOURCES_COUNT = 500
MAX_RESOURCE_TEMPLATES_COUNT = 200
MAX_PROMPT_ARGUMENTS = 32
MAX_PROMPT_ARGUMENT_DESCRIPTION_CHARS = 1024
MAX_RESOURCE_URI_CHARS = 2048
MAX_RESOURCE_NAME_CHARS = 256

type McpName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]
type DisplayName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_RESOURCE_NAME_CHARS,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]
type ResourceUri = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_RESOURCE_URI_CHARS,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]

_URI_TEMPLATE_EXPR = re.compile(r"\{([^{}]*)\}")
_URI_TEMPLATE_VAR = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_URI_TEMPLATE_OPERATORS = frozenset("+#./;?&")


def validate_uri_template(template: str) -> None:
    """Validate the bounded RFC 6570 subset accepted for MCP resource templates."""
    if (
        not isinstance(template, str)
        or not template
        or len(template) > MAX_RESOURCE_URI_CHARS
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in template)
    ):
        raise ValueError("uri_template_invalid")
    position = 0
    for match in _URI_TEMPLATE_EXPR.finditer(template):
        literal = template[position : match.start()]
        if "{" in literal or "}" in literal:
            raise ValueError("uri_template_invalid")
        expression = match.group(1)
        if not expression:
            raise ValueError("uri_template_invalid")
        operator = expression[0] if expression[0] in _URI_TEMPLATE_OPERATORS else ""
        variable_text = expression[1:] if operator else expression
        for variable in variable_text.split(","):
            name = variable.split("*", 1)[0]
            if not _URI_TEMPLATE_VAR.match(name):
                raise ValueError("uri_template_invalid")
        position = match.end()
    tail = template[position:]
    if "{" in tail or "}" in tail:
        raise ValueError("uri_template_invalid")


def resource_template_matches(template: str, uri: str) -> bool:
    """Return whether a concrete URI matches a stored resource URI template."""
    if not isinstance(template, str) or not isinstance(uri, str):
        return False
    parts: list[str] = []
    position = 0
    for match in _URI_TEMPLATE_EXPR.finditer(template):
        parts.append(re.escape(template[position : match.start()]))
        expression = match.group(1)
        operator = expression[0] if expression and expression[0] in _URI_TEMPLATE_OPERATORS else ""
        parts.append(".+" if operator in {"+", "#"} else "[^/?#]+")
        position = match.end()
    parts.append(re.escape(template[position:]))
    try:
        return re.fullmatch("".join(parts), uri) is not None
    except re.error:
        return False


def _validate_schema_hash(value: str) -> str:
    if any(ord(char) < 0x21 or ord(char) > 0x7E for char in value):
        raise ValueError("schema_hash_invalid_characters")
    return value


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IntegrationKind(StrEnum):
    MCP_STDIO = "mcp_stdio"
    MCP_HTTP = "mcp_http"
    NATIVE = "native"


class TransportKind(StrEnum):
    STDIO = "stdio"
    STREAMABLE_HTTP = "streamable_http"
    NATIVE = "native"


class IntegrationSource(StrEnum):
    USER = "user"
    BUNDLED = "bundled"


class MCPServerAuthType(StrEnum):
    NONE = "none"
    BEARER = "bearer"
    OAUTH2 = "oauth2"
    HEADER = "header"
    QUERY = "query"


class OAuth2Flow(StrEnum):
    CLIENT_CREDENTIALS = "client_credentials"
    AUTHORIZATION_CODE = "authorization_code"


def canonical_resource_uri(url: str) -> str:
    """Return the RFC 8707 canonical resource URI used by MCP OAuth requests."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    default_port = 443 if scheme == "https" else 80
    authority = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if port is not None and port != default_port:
        authority = f"{authority}:{port}"
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, authority, path, "", ""))


def validate_mcp_auth(
    auth_type: MCPServerAuthType,
    *,
    auth_header: str | None,
    auth_query_param: str | None,
    oauth2_flow: OAuth2Flow = OAuth2Flow.CLIENT_CREDENTIALS,
    oauth2_authorization_url: str | None = None,
    oauth2_token_url: str | None,
    oauth2_client_id: str | None,
    has_secret: bool,
) -> None:
    del oauth2_client_id
    if auth_type is MCPServerAuthType.NONE:
        return
    if auth_type is MCPServerAuthType.HEADER:
        if not auth_header or not _HEADER_NAME_PATTERN.match(auth_header):
            raise ValueError("auth_header_required")
        if not has_secret:
            raise ValueError("secret_required")
    elif auth_type is MCPServerAuthType.QUERY:
        if not auth_query_param or not _QUERY_PARAM_PATTERN.match(auth_query_param):
            raise ValueError("auth_query_param_required")
        if not has_secret:
            raise ValueError("secret_required")
    elif auth_type is MCPServerAuthType.OAUTH2:
        if oauth2_token_url:
            parts = urlsplit(oauth2_token_url)
            if parts.scheme != "https" or not parts.hostname:
                raise ValueError("oauth2_token_url_invalid")
        if oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE and oauth2_authorization_url:
            auth_parts = urlsplit(oauth2_authorization_url)
            if auth_parts.scheme != "https" or not auth_parts.hostname:
                raise ValueError("oauth2_authorization_url_invalid")
    elif not has_secret:
        raise ValueError("secret_required")


class WidgetMode(StrEnum):
    TEMPLATE = "template"
    GUIDELINE = "guideline"


class WidgetOrigin(StrEnum):
    MCP = "mcp"
    NEUTRAL = "neutral"


class IntegrationCreate(Model):
    label: Label
    kind: IntegrationKind = IntegrationKind.MCP_HTTP
    endpoint: str | None = Field(default=None, max_length=2048)
    command: str | None = Field(default=None, max_length=255)
    args: tuple[str, ...] = ()
    cwd: str | None = Field(default=None, max_length=1024)
    auth_type: MCPServerAuthType = MCPServerAuthType.NONE
    auth_header: str | None = Field(default=None, max_length=128)
    auth_query_param: str | None = Field(default=None, max_length=128)
    oauth2_flow: OAuth2Flow = OAuth2Flow.CLIENT_CREDENTIALS
    oauth2_authorization_url: str | None = Field(default=None, max_length=2048)
    oauth2_token_url: str | None = Field(default=None, max_length=2048)
    oauth2_client_id: str | None = Field(default=None, max_length=2048)
    oauth2_scope: str | None = Field(default=None, max_length=512)
    secret: str | None = Field(default=None, max_length=4096)
    enabled: bool = True
    config_schema: dict[str, object] = Field(default_factory=dict)

    @field_validator("label")
    @classmethod
    def _strip_label(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _check_transport_fields(self) -> IntegrationCreate:
        if self.kind is IntegrationKind.MCP_HTTP:
            if not self.endpoint:
                raise ValueError("endpoint_required")
        elif self.kind is IntegrationKind.MCP_STDIO:
            if not self.command:
                raise ValueError("command_required")
            if not self.command.strip():
                raise ValueError("command_required")
        elif self.kind is IntegrationKind.NATIVE and (self.endpoint or self.command):
            raise ValueError("native_transport_not_allowed")
        if self.kind is IntegrationKind.MCP_STDIO and self.endpoint is not None:
            raise ValueError("endpoint_not_allowed_for_stdio")
        if self.kind is IntegrationKind.MCP_HTTP and self.command is not None:
            raise ValueError("command_not_allowed_for_http")
        if self.kind is not IntegrationKind.MCP_STDIO and self.cwd is not None:
            raise ValueError("cwd_not_allowed_for_kind")
        if self.kind is IntegrationKind.MCP_HTTP:
            validate_mcp_auth(
                self.auth_type,
                auth_header=self.auth_header,
                auth_query_param=self.auth_query_param,
                oauth2_flow=self.oauth2_flow,
                oauth2_authorization_url=self.oauth2_authorization_url,
                oauth2_token_url=self.oauth2_token_url,
                oauth2_client_id=self.oauth2_client_id,
                has_secret=bool(self.secret and self.secret.strip()),
            )
        elif self.auth_type is not MCPServerAuthType.NONE:
            raise ValueError("auth_not_allowed")
        return self


class IntegrationUpdate(Model):
    label: Label | None = None
    endpoint: str | None = Field(default=None, max_length=2048)
    command: str | None = Field(default=None, max_length=255)
    args: tuple[str, ...] | None = None
    cwd: str | None = Field(default=None, max_length=1024)
    auth_type: MCPServerAuthType | None = None
    auth_header: str | None = Field(default=None, max_length=128)
    auth_query_param: str | None = Field(default=None, max_length=128)
    oauth2_flow: OAuth2Flow | None = None
    oauth2_authorization_url: str | None = Field(default=None, max_length=2048)
    oauth2_token_url: str | None = Field(default=None, max_length=2048)
    oauth2_client_id: str | None = Field(default=None, max_length=2048)
    oauth2_scope: str | None = Field(default=None, max_length=512)
    secret: str | None = Field(default=None, max_length=4096)
    clear_secret: bool = False
    enabled: bool | None = None


class Integration(Model):
    """Registered data-source MCP. One manager owns all of them (ADR-016)."""

    id: UUID
    owner_id: UUID
    label: str
    kind: IntegrationKind
    source: IntegrationSource = IntegrationSource.USER
    endpoint: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    cwd: str | None = None
    secret_ref: str | None = None
    auth_type: MCPServerAuthType = MCPServerAuthType.NONE
    auth_header: str | None = None
    auth_query_param: str | None = None
    oauth2_flow: OAuth2Flow = OAuth2Flow.CLIENT_CREDENTIALS
    oauth2_authorization_url: str | None = None
    oauth2_token_url: str | None = None
    oauth2_client_id: str | None = None
    oauth2_scope: str | None = None
    enabled: bool = True
    config_schema: dict[str, object] = Field(default_factory=dict)
    server_fingerprint: str | None = None
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_secret(self) -> bool:
        return self.secret_ref is not None and self.secret_ref.startswith(
            "secret://mcp/"
        )

    @property
    def transport(self) -> TransportKind:
        return _TRANSPORTS[self.kind]


_TRANSPORTS = {
    IntegrationKind.MCP_STDIO: TransportKind.STDIO,
    IntegrationKind.MCP_HTTP: TransportKind.STREAMABLE_HTTP,
    IntegrationKind.NATIVE: TransportKind.NATIVE,
}


class ToolSpec(Model):
    name: Identifier
    description: str = Field(default="", max_length=MAX_TOOL_DESCRIPTION_CHARS)
    schema_hash: str = Field(default="", max_length=MAX_TOOL_SCHEMA_HASH_CHARS)

    @field_validator("schema_hash")
    @classmethod
    def _check_schema_hash(cls, value: str) -> str:
        return _validate_schema_hash(value)


class IntegrationTool(Model):
    integration_id: UUID
    name: Identifier
    description: str = Field(default="", max_length=MAX_TOOL_DESCRIPTION_CHARS)
    schema_hash: str = Field(default="", max_length=MAX_TOOL_SCHEMA_HASH_CHARS)
    input_schema: dict[str, object] | None = None
    output_schema: dict[str, object] | None = None
    effect: Effect = Effect.SERVER_WRITE
    enabled: bool = True

    @field_validator("schema_hash")
    @classmethod
    def _check_schema_hash(cls, value: str) -> str:
        return _validate_schema_hash(value)


class PromptArgument(Model):
    name: McpName
    description: str = Field(
        default="", max_length=MAX_PROMPT_ARGUMENT_DESCRIPTION_CHARS
    )
    required: bool = False


class IntegrationPrompt(Model):
    integration_id: UUID
    name: McpName
    title: str = Field(default="", max_length=MAX_RESOURCE_NAME_CHARS)
    description: str = Field(default="", max_length=MAX_TOOL_DESCRIPTION_CHARS)
    arguments: tuple[PromptArgument, ...] = ()
    enabled: bool = True

    @model_validator(mode="after")
    def _check_arguments(self) -> IntegrationPrompt:
        if len(self.arguments) > MAX_PROMPT_ARGUMENTS:
            raise ValueError("too_many_prompt_arguments")
        names = [argument.name for argument in self.arguments]
        if len(set(names)) != len(names):
            raise ValueError("duplicate_prompt_argument")
        return self


class IntegrationResource(Model):
    integration_id: UUID
    uri: ResourceUri
    name: DisplayName
    title: str = Field(default="", max_length=MAX_RESOURCE_NAME_CHARS)
    description: str = Field(default="", max_length=MAX_TOOL_DESCRIPTION_CHARS)
    mime_type: str | None = Field(default=None, max_length=128)
    enabled: bool = True


class IntegrationResourceTemplate(Model):
    integration_id: UUID
    uri_template: ResourceUri
    name: DisplayName
    title: str = Field(default="", max_length=MAX_RESOURCE_NAME_CHARS)
    description: str = Field(default="", max_length=MAX_TOOL_DESCRIPTION_CHARS)
    mime_type: str | None = Field(default=None, max_length=128)
    enabled: bool = True

    @model_validator(mode="after")
    def _check_template(self) -> IntegrationResourceTemplate:
        validate_uri_template(self.uri_template)
        return self


class WidgetSpec(Model):
    """Validated widget definition from an MCP server or neutral generator."""

    widget_id: WidgetId
    mode: WidgetMode
    template: str | None = None
    guideline: str | None = None
    params_schema: dict[str, object] = Field(default_factory=dict)
    version: int = Field(default=1, ge=1)
    template_hash: str = ""
    enabled: bool = True
    origin: WidgetOrigin = WidgetOrigin.MCP
    tool_name: str | None = Field(default=None, max_length=128)
    schema_fingerprint: str = Field(default="", max_length=128)

    @model_validator(mode="before")
    @classmethod
    def _ignore_legacy_placement(cls, data: object) -> object:
        if isinstance(data, dict) and "placement" in data:
            cleaned = dict(data)
            cleaned.pop("placement")
            return cleaned
        return data

    @model_validator(mode="after")
    def _check_payload(self) -> WidgetSpec:
        if self.mode is WidgetMode.TEMPLATE:
            if not self.template or not self.template.strip():
                raise ValueError("template_required")
            if self.guideline is not None:
                raise ValueError("guideline_not_allowed_in_template_mode")
        else:
            if not self.guideline or not self.guideline.strip():
                raise ValueError("guideline_required")
            if self.template is not None:
                raise ValueError("template_not_allowed_in_guideline_mode")
        if self.origin is WidgetOrigin.NEUTRAL:
            if not self.tool_name or not self.tool_name.strip():
                raise ValueError("tool_name_required")
            if self.mode is not WidgetMode.TEMPLATE:
                raise ValueError("neutral_widget_requires_template")
            if not self.schema_fingerprint:
                raise ValueError("schema_fingerprint_required")
        elif self.tool_name is not None:
            raise ValueError("mcp_widget_tool_name_not_allowed")
        return self


class MCPServerUnavailable(RuntimeError):
    """The integration is disabled, unreachable, or its transport failed."""

    def __init__(self, code: str = "integration_disabled") -> None:
        super().__init__(code)
        self.code = code


class IntegrationLabelConflict(ValueError):
    def __init__(self) -> None:
        super().__init__("integration_label_conflict")


class IntegrationTransportDenied(ValueError):
    """The transport endpoint/command is outside the configured allowlist."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class IntegrationMissing(LookupError):
    """The requested integration does not exist for this owner."""


def integration_missing() -> IntegrationMissing:
    return IntegrationMissing("integration_missing")


class IntegrationRepository(Protocol):
    async def list_integrations(self, owner_id: UUID) -> list[Integration]: ...

    async def get_integration(
        self, owner_id: UUID, integration_id: UUID
    ) -> Integration: ...

    async def create_integration(self, integration: Integration) -> Integration: ...

    async def update_integration(self, integration: Integration) -> Integration: ...

    async def delete_integration(
        self, owner_id: UUID, integration_id: UUID
    ) -> None: ...

    async def list_tools(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationTool]: ...

    async def replace_tools(
        self, owner_id: UUID, integration_id: UUID, tools: list[IntegrationTool]
    ) -> None: ...

    async def list_prompts(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationPrompt]: ...

    async def replace_prompts(
        self, owner_id: UUID, integration_id: UUID, prompts: list[IntegrationPrompt]
    ) -> None: ...

    async def list_resources(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationResource]: ...

    async def replace_resources(
        self, owner_id: UUID, integration_id: UUID, resources: list[IntegrationResource]
    ) -> None: ...

    async def list_resource_templates(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationResourceTemplate]: ...

    async def replace_resource_templates(
        self,
        owner_id: UUID,
        integration_id: UUID,
        templates: list[IntegrationResourceTemplate],
    ) -> None: ...

    async def list_widgets(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[WidgetSpec]: ...

    async def replace_widgets(
        self, owner_id: UUID, integration_id: UUID, widgets: list[WidgetSpec]
    ) -> None: ...

    async def set_secret(
        self, owner_id: UUID, integration_id: UUID, value: str
    ) -> None: ...

    async def get_secret(self, owner_id: UUID, integration_id: UUID) -> str | None: ...

    async def delete_secret(self, owner_id: UUID, integration_id: UUID) -> None: ...


def canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def template_hash(template: str) -> str:
    return hashlib.sha256(template.encode()).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "MAX_PROMPTS_COUNT",
    "MAX_PROMPT_ARGUMENTS",
    "MAX_PROMPT_ARGUMENT_DESCRIPTION_CHARS",
    "MAX_RESOURCES_COUNT",
    "MAX_RESOURCE_NAME_CHARS",
    "MAX_RESOURCE_TEMPLATES_COUNT",
    "MAX_RESOURCE_URI_CHARS",
    "MAX_TOOL_DESCRIPTION_CHARS",
    "MAX_TOOL_SCHEMA_HASH_CHARS",
    "DisplayName",
    "Identifier",
    "Integration",
    "IntegrationCreate",
    "IntegrationKind",
    "IntegrationLabelConflict",
    "IntegrationPrompt",
    "IntegrationRepository",
    "IntegrationResource",
    "IntegrationResourceTemplate",
    "IntegrationSource",
    "IntegrationTool",
    "IntegrationUpdate",
    "MCPServerAuthType",
    "MCPServerUnavailable",
    "McpName",
    "OAuth2Flow",
    "PromptArgument",
    "ResourceUri",
    "ToolSpec",
    "TransportKind",
    "WidgetId",
    "WidgetMode",
    "WidgetOrigin",
    "WidgetSpec",
    "canonical_hash",
    "canonical_resource_uri",
    "resource_template_matches",
    "template_hash",
    "validate_mcp_auth",
    "validate_uri_template",
]
