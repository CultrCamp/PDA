"""Single MCP manager: registration, discovery, connection, removal (ADR-016)."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import inspect
import json
import logging
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from weakref import WeakValueDictionary

import httpx2
from pydantic import JsonValue, ValidationError

from pda_logging import LogLevel, get_logger
from pda_logging.redaction import (
    classify_exception,
    redact_path,
    redact_sensitive_text,
)
from pda_mcp.discovery import (
    OAuthDiscovery,
    OAuthDiscoveryError,
    discover_oauth,
    is_client_id_metadata_url,
    register_oauth_client,
)
from pda_mcp.model import (
    MAX_PROMPT_ARGUMENT_DESCRIPTION_CHARS,
    MAX_PROMPT_ARGUMENTS,
    MAX_PROMPTS_COUNT,
    MAX_RESOURCE_NAME_CHARS,
    MAX_RESOURCE_TEMPLATES_COUNT,
    MAX_RESOURCES_COUNT,
    MAX_TOOL_DESCRIPTION_CHARS,
    Integration,
    IntegrationCreate,
    IntegrationKind,
    IntegrationMissing,
    IntegrationPrompt,
    IntegrationRepository,
    IntegrationResource,
    IntegrationResourceTemplate,
    IntegrationSource,
    IntegrationTool,
    IntegrationTransportDenied,
    IntegrationUpdate,
    MCPServerAuthType,
    MCPServerUnavailable,
    OAuth2Flow,
    PromptArgument,
    WidgetMode,
    WidgetOrigin,
    WidgetSpec,
    canonical_hash,
    resource_template_matches,
    validate_mcp_auth,
)
from pda_mcp.oauth import (
    PendingOAuthStore,
    build_authorization_url,
    client_secret_from_blob,
    exchange_authorization_code,
    merge_tokens,
    needs_refresh,
    parse_secret_blob,
    pkce_challenge,
    refresh_authorization_code_token,
    refresh_token_from_blob,
    serialize_secret_blob,
)
from pda_mcp.protocol import (
    PDA_META_TOOL_EFFECT,
    MCPInputRequired,
    MCPToolErrorResult,
    bound_content_blocks,
    coerce_tool_outcome,
)
from pda_mcp.templates import TemplateValidationError, validate_widget_spec
from pda_mcp.transports import (
    MCPTransport,
    TransportUnavailable,
    build_transport,
    close_integration_transport,
    validate_cwd_registration,
    validate_cwd_runtime,
)
from pda_security.safe_destination import SafeDestinationValidator
from pda_security.schema import accept_tool_schema, validate_instance
from pda_security.tools import (
    Effect,
    ToolAudit,
    ToolError,
    ToolInputRequired,
    ToolOutputInvalid,
    Trace,
    unavailable_tool_error,
)

type ToolDiscovery = Callable[[Integration, object], Awaitable[list[dict[str, object]]]]
type WidgetDiscovery = Callable[
    [Integration, object], Awaitable[list[dict[str, object]]]
]
type Connector = Callable[[Integration], Awaitable[None]]
type TransportFactory = (
    Callable[[Integration, str | None], Awaitable[MCPTransport]]
    | Callable[[Integration, str | None], MCPTransport]
)
type WidgetTemplateGenerator = Callable[
    [Integration, IntegrationTool],
    Awaitable[object] | object,
]
type WidgetAuditRecorder = Callable[[ToolAudit], Awaitable[None] | None]


def _widget_template_result(
    raw: object,
) -> tuple[str | None, dict[str, JsonValue] | None]:
    """Extract a generated template and optional token usage from a generator result."""
    if isinstance(raw, str):
        return raw, None
    template = getattr(raw, "template", None)
    if not isinstance(template, str):
        return None, None
    usage_obj = getattr(raw, "usage", None)
    if usage_obj is None:
        return template, None
    usage: dict[str, JsonValue] = {
        "prompt_tokens": getattr(usage_obj, "prompt_tokens", None),
        "completion_tokens": getattr(usage_obj, "completion_tokens", None),
        "total_tokens": getattr(usage_obj, "total_tokens", None),
        "measured": getattr(usage_obj, "measured", None),
    }
    return template, usage


_WIDGET_ID_PREFIX = "tool."
_WIDGET_ID_MAX_LENGTH = 64
_WIDGET_ID_HASH_LENGTH = 8


def _tool_widget_id(tool_name: str) -> str:
    """Readable neutral widget id naming the tool whose output it renders."""
    sanitized = re.sub(r"[^A-Za-z0-9_.-]", "_", tool_name)
    if sanitized == tool_name and len(sanitized) <= (
        _WIDGET_ID_MAX_LENGTH - len(_WIDGET_ID_PREFIX)
    ):
        return f"{_WIDGET_ID_PREFIX}{sanitized}"
    digest = hashlib.sha256(tool_name.encode("utf-8")).hexdigest()[
        :_WIDGET_ID_HASH_LENGTH
    ]
    keep = _WIDGET_ID_MAX_LENGTH - len(_WIDGET_ID_PREFIX) - 1 - len(digest)
    return f"{_WIDGET_ID_PREFIX}{sanitized[:keep]}_{digest}"


def _tool_widget_fingerprint(tool: IntegrationTool) -> str:
    """Fingerprint the outputSchema signature a matched widget renders.

    Regeneration depends only on the tool's outputSchema: the template
    context is the validated output object, so description or inputSchema
    changes keep the existing matched widget and its version.
    """
    return canonical_hash({"output": tool.output_schema})


logger = logging.getLogger(__name__)
_WIDGET_LOGGER = get_logger("widget")
_WIDGET_TEMPLATE_CANDIDATES_EVENT = "widget.template.candidates"
_WIDGET_TEMPLATE_RECEIVED_EVENT = "widget.template.received"
_WIDGET_TEMPLATE_GENERATED_EVENT = "widget.template.generated"
_WIDGET_TEMPLATE_FAILED_EVENT = "widget.template.generation_failed"
_WIDGET_TEMPLATE_AUDIT_FAILED_EVENT = "widget.template.audit_failed"
_TEMPLATE_HASH_LOG_CHARS = 12


def _safe_exception_code(exc: BaseException) -> str:
    """Return a bounded log-safe code without raw messages or untrusted data."""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code[:128]
    return type(exc).__name__[:128]


def _safe_log_text(value: object, limit: int = 128) -> str:
    """Redact secrets and control characters from an external log value."""
    return redact_sensitive_text(str(value)[:limit])


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _build_default_transport(
    integration: Integration,
    secret: str | None,
    *,
    command_allowlist: frozenset[str],
    cwd_allowlist: frozenset[str],
    max_concurrency: int,
    validator: SafeDestinationValidator,
) -> MCPTransport:
    return build_transport(
        integration,
        command_allowlist=command_allowlist,
        cwd_allowlist=cwd_allowlist,
        secret=secret,
        max_concurrency=max_concurrency,
        validator=validator,
    )


def _host(endpoint: str) -> str:
    parts = urlsplit(endpoint)
    if parts.scheme != "https" or not parts.hostname:
        raise IntegrationTransportDenied("endpoint_not_allowed")
    return parts.hostname.lower()


def _normalize_auth_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


_MAIL_TOOL_EFFECTS: dict[str, Effect] = {
    "email_read": Effect.EMAIL_READ,
    "email_write": Effect.EMAIL_WRITE,
}
_MAIL_ACCOUNT_SCOPED_TOOLS = frozenset(
    {"mail_search", "mail_get", "mail_mark_read", "mail_send"}
)


def _is_mail_mcp(integration: Integration) -> bool:
    return integration.config_schema.get("mail_mcp") is True


def classify_tool_effect(
    integration: Integration,
    name: str,
    reported_effect: object = None,
) -> Effect:
    """Resolve a tool's effective effect without trusting MCP metadata.

    Priority:
    1. STDIO mail MCP integrations honor ``config_schema["tool_effects"]``
       using only ``email_read``/``email_write``; unknown tools or values fail
       closed to ``Effect.SERVER_WRITE``.
    2. User-registered integrations always classify as ``Effect.USER_MCP``;
       MCP-reported effects, annotations, stored rows and
       ``config_schema["tool_effects"]`` are ignored.
    3. Bundled (server-owned) ``config_schema["tool_effects"]`` entry;
       invalid values fail closed to ``Effect.SERVER_WRITE``.
    4. Bundled (server-owned) integration's reported effect; invalid denies.
    5. Everything else fails closed to ``Effect.SERVER_WRITE``.
    """
    if _is_mail_mcp(integration) and integration.kind is IntegrationKind.MCP_STDIO:
        configured = integration.config_schema.get("tool_effects")
        if isinstance(configured, Mapping):
            value = configured.get(name)
            if isinstance(value, str):
                return _MAIL_TOOL_EFFECTS.get(value, Effect.SERVER_WRITE)
        return Effect.SERVER_WRITE
    if integration.source is IntegrationSource.USER:
        return Effect.USER_MCP
    if integration.source is IntegrationSource.BUNDLED:
        configured = integration.config_schema.get("tool_effects")
        if isinstance(configured, dict) and name in configured:
            value = configured.get(name)
            if isinstance(value, str):
                try:
                    return Effect(value)
                except ValueError:
                    return Effect.SERVER_WRITE
            return Effect.SERVER_WRITE
        if isinstance(reported_effect, str):
            try:
                return Effect(reported_effect)
            except ValueError:
                return Effect.SERVER_WRITE
        return Effect.SERVER_WRITE
    return Effect.SERVER_WRITE


def _validate_mail_account_scope(
    integration: Integration, name: str, arguments: Mapping[str, object]
) -> None:
    """Re-check the integration's stored mail account scope before dispatch."""
    if not _is_mail_mcp(integration):
        return
    raw_scope = integration.config_schema.get("account_ids")
    if not isinstance(raw_scope, list) or not raw_scope:
        return
    allowed: set[UUID] = set()
    for item in raw_scope:
        if not isinstance(item, str):
            raise ToolError("mail_account_access_denied")
        try:
            allowed.add(UUID(item))
        except (AttributeError, TypeError, ValueError):
            raise ToolError("mail_account_access_denied") from None
    if "account_id" not in arguments and name not in _MAIL_ACCOUNT_SCOPED_TOOLS:
        return
    raw_account = arguments.get("account_id")
    if isinstance(raw_account, UUID):
        account_id = raw_account
    elif isinstance(raw_account, str):
        try:
            account_id = UUID(raw_account)
        except (AttributeError, TypeError, ValueError):
            raise ToolError("mail_account_access_denied") from None
    else:
        raise ToolError("mail_account_access_denied")
    if account_id not in allowed:
        raise ToolError("mail_account_access_denied")


def _widgets_suppressed(integration: Integration) -> bool:
    """Mail MCP integrations never generate widgets."""
    return _is_mail_mcp(integration)


class ToolDisabled(MCPServerUnavailable, ToolError):
    """The MCP tool was deleted or disabled before dispatch."""

    def __init__(self) -> None:
        ToolError.__init__(self, "tool_disabled", 403)


class ToolDefinitionChanged(MCPServerUnavailable, ToolError):
    """The MCP tool definition changed after the catalog snapshot."""

    def __init__(self) -> None:
        ToolError.__init__(self, "tool_definition_changed", 409)


def _normalized_secret_ref(integration: Integration) -> str | None:
    """Treat legacy/absent and canonical OAuth secret refs as equivalent.

    OAuth refresh and legacy backfill may populate ``secret_ref`` without
    changing tool behavior; any non-canonical reference still differs.
    """
    if integration.secret_ref is None:
        return None
    if integration.secret_ref == f"secret://mcp/{integration.id}":
        return None
    return integration.secret_ref


def _integration_definition_signature(integration: Integration) -> tuple[object, ...]:
    """Stable definition-relevant fields for revalidation comparisons.

    Excludes metadata such as ``label``, timestamps, server fingerprint and
    widget capability that do not alter tool execution or authorization.
    """
    return (
        integration.id,
        integration.owner_id,
        integration.kind,
        integration.source,
        integration.endpoint,
        integration.command,
        integration.args,
        integration.cwd,
        integration.auth_type,
        integration.auth_header,
        integration.auth_query_param,
        integration.oauth2_flow,
        integration.oauth2_authorization_url,
        integration.oauth2_token_url,
        integration.oauth2_client_id,
        integration.oauth2_scope,
        integration.enabled,
        integration.config_schema,
        _normalized_secret_ref(integration),
    )


def integration_definition_changed(expected: Integration, current: Integration) -> bool:
    return _integration_definition_signature(expected) != (
        _integration_definition_signature(current)
    )


def tool_definition_changed(
    expected: IntegrationTool, current: IntegrationTool
) -> bool:
    return (
        current.integration_id != expected.integration_id
        or current.name != expected.name
        or current.schema_hash != expected.schema_hash
        or current.description != expected.description
        or current.effect != expected.effect
    )


def prompt_definition_changed(
    expected: IntegrationPrompt, current: IntegrationPrompt
) -> bool:
    return (
        current.integration_id != expected.integration_id
        or current.name != expected.name
        or current.title != expected.title
        or current.description != expected.description
        or current.arguments != expected.arguments
    )


def resource_definition_changed(
    expected: IntegrationResource, current: IntegrationResource
) -> bool:
    return (
        current.integration_id != expected.integration_id
        or current.uri != expected.uri
        or current.name != expected.name
        or current.title != expected.title
        or current.description != expected.description
        or current.mime_type != expected.mime_type
    )


def resource_template_definition_changed(
    expected: IntegrationResourceTemplate, current: IntegrationResourceTemplate
) -> bool:
    return (
        current.integration_id != expected.integration_id
        or current.uri_template != expected.uri_template
        or current.name != expected.name
        or current.title != expected.title
        or current.description != expected.description
        or current.mime_type != expected.mime_type
    )


def validate_prompt_arguments(
    prompt: IntegrationPrompt, arguments: object
) -> dict[str, str]:
    """Validate model-provided prompt arguments against the stored prompt."""
    if not isinstance(arguments, Mapping):
        raise ToolError("invalid_arguments", 422)
    if len(arguments) > MAX_PROMPT_ARGUMENTS:
        raise ToolError("invalid_arguments", 422)
    allowed = {argument.name: argument for argument in prompt.arguments}
    validated: dict[str, str] = {}
    for key, value in arguments.items():
        if not isinstance(key, str) or key not in allowed or not isinstance(value, str):
            raise ToolError("invalid_arguments", 422)
        if len(value) > 4096:
            raise ToolError("invalid_arguments", 422)
        validated[key] = value
    for argument in prompt.arguments:
        if argument.required and argument.name not in validated:
            raise ToolError("invalid_arguments", 422)
    try:
        encoded = json.dumps(validated, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        raise ToolError("invalid_arguments", 422) from None
    if len(encoded.encode("utf-8")) > 4096:
        raise ToolError("invalid_arguments", 422)
    return validated


class MCPManager:
    """One manager for every data-source MCP; widget capability is a flag (ADR-016)."""

    def __init__(
        self,
        repository: IntegrationRepository,
        *,
        command_allowlist: frozenset[str] = frozenset(),
        cwd_allowlist: frozenset[str] = frozenset(),
        transport_factory: TransportFactory | None = None,
        max_concurrency: int = 4,
        oauth_http_transport: httpx2.AsyncBaseTransport | None = None,
        oauth_timeout_seconds: float = 10.0,
        client_metadata_url: str | None = None,
        validator: SafeDestinationValidator | None = None,
        widget_generator: WidgetTemplateGenerator | None = None,
        widget_audit: WidgetAuditRecorder | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        self._max_concurrency = max_concurrency
        self.widget_generator = widget_generator
        self.widget_audit = widget_audit
        self._schema_invalid: dict[UUID, frozenset[str]] = {}
        self._slots: WeakValueDictionary[UUID, asyncio.Semaphore] = (
            WeakValueDictionary()
        )
        self.repository = repository
        self.command_allowlist = command_allowlist
        self.cwd_allowlist = cwd_allowlist
        self._oauth_http_transport = oauth_http_transport
        self._oauth_timeout_seconds = oauth_timeout_seconds
        self._client_metadata_url = (
            client_metadata_url.strip() if client_metadata_url else None
        )
        self._validator = validator or SafeDestinationValidator()
        if transport_factory is None and validator is not None:
            transport_factory = functools.partial(
                _build_default_transport,
                command_allowlist=command_allowlist,
                cwd_allowlist=cwd_allowlist,
                max_concurrency=max_concurrency,
                validator=self._validator,
            )
        self.transport_factory = transport_factory
        self._oauth_states = PendingOAuthStore()

    def _oauth_metadata_missing(self, integration: Integration) -> bool:
        if (
            integration.kind is not IntegrationKind.MCP_HTTP
            or integration.auth_type is not MCPServerAuthType.OAUTH2
        ):
            return False
        if not integration.oauth2_token_url:
            return True
        if (
            integration.oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE
            and not integration.oauth2_authorization_url
        ):
            return True
        return not integration.oauth2_client_id

    def _stored_oauth_issuer(self, integration: Integration) -> tuple[str | None, bool]:
        stored = integration.config_schema.get("oauth_discovery")
        if not isinstance(stored, dict):
            return None, False
        raw_issuer = stored.get("issuer")
        issuer = raw_issuer if isinstance(raw_issuer, str) and raw_issuer else None
        return issuer, stored.get("issuer_required") is True

    def _oauth_discovery_updates(
        self, integration: Integration, discovery: OAuthDiscovery
    ) -> dict[str, object]:
        updates: dict[str, object] = {}
        if not integration.oauth2_token_url:
            updates["oauth2_token_url"] = discovery.token_url
        if discovery.flow is not integration.oauth2_flow:
            updates["oauth2_flow"] = discovery.flow
        if (
            discovery.flow is OAuth2Flow.AUTHORIZATION_CODE
            and not integration.oauth2_authorization_url
            and discovery.authorization_url
        ):
            updates["oauth2_authorization_url"] = discovery.authorization_url
        if not integration.oauth2_scope and discovery.scope:
            updates["oauth2_scope"] = discovery.scope
        discovery_meta: dict[str, object] = {
            "issuer": discovery.issuer,
            "issuer_required": (
                discovery.authorization_response_iss_parameter_supported
            ),
        }
        if integration.config_schema.get("oauth_discovery") != discovery_meta:
            config_schema = dict(integration.config_schema)
            config_schema["oauth_discovery"] = discovery_meta
            updates["config_schema"] = config_schema
        return updates

    async def _ensure_oauth_client(
        self,
        integration: Integration,
        discovery: OAuthDiscovery,
        *,
        redirect_uri: str | None,
    ) -> tuple[dict[str, object], str | None, OAuthDiscoveryError | None]:
        if integration.oauth2_client_id:
            return {}, None, None
        if (
            discovery.flow is OAuth2Flow.AUTHORIZATION_CODE
            and discovery.client_id_metadata_document_supported
            and is_client_id_metadata_url(self._client_metadata_url)
        ):
            assert self._client_metadata_url is not None
            return {"oauth2_client_id": self._client_metadata_url}, None, None
        if discovery.flow is OAuth2Flow.AUTHORIZATION_CODE and redirect_uri is None:
            return {}, None, None
        try:
            client_id, client_secret = await register_oauth_client(
                discovery.registration_endpoint,
                flow=discovery.flow,
                scope=(integration.oauth2_scope or discovery.scope),
                redirect_uri=redirect_uri,
                transport=self._oauth_http_transport,
                timeout=self._oauth_timeout_seconds,
                validator=self._validator,
            )
        except OAuthDiscoveryError as exc:
            logger.info(
                "mcp_oauth_registration_unavailable integration_id=%s code=%s",
                integration.id,
                exc.code,
            )
            return {}, None, exc
        return {"oauth2_client_id": client_id}, client_secret, None

    async def _ensure_oauth_configuration(
        self,
        integration: Integration,
        *,
        redirect_uri: str | None = None,
        raise_errors: bool = False,
        discover_scope: bool = False,
        verify_issuer: bool = False,
    ) -> tuple[Integration, OAuthDiscovery | None]:
        """Auto-discover OAuth metadata and register a client when fields are blank."""
        if (
            integration.kind is not IntegrationKind.MCP_HTTP
            or integration.auth_type is not MCPServerAuthType.OAUTH2
        ):
            return integration, None
        missing = self._oauth_metadata_missing(integration)
        scope_missing = discover_scope and not integration.oauth2_scope
        issuer_missing = (
            verify_issuer and self._stored_oauth_issuer(integration)[0] is None
        )
        if not missing and not scope_missing and not issuer_missing:
            return integration, None
        try:
            discovery = await discover_oauth(
                integration.endpoint or "",
                flow=integration.oauth2_flow,
                transport=self._oauth_http_transport,
                timeout=self._oauth_timeout_seconds,
                validator=self._validator,
            )
        except OAuthDiscoveryError as exc:
            if missing and raise_errors:
                raise IntegrationTransportDenied(exc.code) from exc
            logger.info(
                "mcp_oauth_discovery_unavailable integration_id=%s code=%s",
                integration.id,
                exc.code,
            )
            return integration, None

        updates = self._oauth_discovery_updates(integration, discovery)
        (
            client_updates,
            client_secret,
            registration_error,
        ) = await self._ensure_oauth_client(
            integration, discovery, redirect_uri=redirect_uri
        )
        updates.update(client_updates)
        existing_secret = (
            await self.repository.get_secret(integration.owner_id, integration.id)
            if client_secret
            else None
        )
        new_secret_value: str | None = None
        if client_secret:
            if discovery.flow is OAuth2Flow.AUTHORIZATION_CODE:
                blob = parse_secret_blob(existing_secret)
                if not client_secret_from_blob(blob):
                    blob["client_secret"] = client_secret
                    new_secret_value = serialize_secret_blob(blob)
            elif not existing_secret:
                new_secret_value = client_secret

        if updates:
            updates["updated_at"] = _utc_now()
        if new_secret_value is not None:
            updates["secret_ref"] = f"secret://mcp/{integration.id}"
            updates["updated_at"] = _utc_now()
        updated = integration.model_copy(update=updates) if updates else integration
        if updated != integration:
            if new_secret_value is not None:
                await self.repository.set_secret(
                    integration.owner_id, integration.id, new_secret_value
                )
            try:
                updated = await self.repository.update_integration(updated)
            except Exception:
                if new_secret_value is not None:
                    if existing_secret is not None:
                        await self.repository.set_secret(
                            integration.owner_id, integration.id, existing_secret
                        )
                    else:
                        await self.repository.delete_secret(
                            integration.owner_id, integration.id
                        )
                raise
        if registration_error is not None and raise_errors:
            raise IntegrationTransportDenied(
                registration_error.code
            ) from registration_error
        return updated, discovery

    async def _transport(self, integration: Integration) -> MCPTransport | None:
        integration, _ = await self._ensure_oauth_configuration(integration)
        self.validate_transport(integration)
        if self.transport_factory is None:
            return None
        secret = await self.repository.get_secret(integration.owner_id, integration.id)
        if (
            integration.kind is IntegrationKind.MCP_HTTP
            and integration.auth_type is MCPServerAuthType.OAUTH2
            and integration.oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE
        ):
            secret = await self._refresh_oauth_secret(integration, secret)
        try:
            value = self.transport_factory(integration, secret)
            if inspect.isawaitable(value):
                return await value
            return value
        except TransportUnavailable:
            raise
        except ValueError as exc:
            raise TransportUnavailable(str(exc) or "transport_unavailable") from exc

    def validate_transport(self, integration: Integration) -> None:
        """Re-check transport allowlists and cwd at call/pre-check time."""
        self._check_transport(
            integration.kind,
            integration.endpoint,
            integration.command,
            integration.cwd,
            integration.auth_type,
            integration.oauth2_token_url,
            cwd_validator=validate_cwd_runtime,
        )

    async def _refresh_oauth_secret(
        self, integration: Integration, secret: str | None
    ) -> str | None:
        blob = parse_secret_blob(secret)
        if not needs_refresh(blob):
            return secret
        refresh_token = refresh_token_from_blob(blob)
        if not refresh_token:
            return secret
        try:
            tokens = await refresh_authorization_code_token(
                integration,
                refresh_token=refresh_token,
                client_secret=client_secret_from_blob(blob),
                transport=self._oauth_http_transport,
                timeout=self._oauth_timeout_seconds,
                validator=self._validator,
            )
        except Exception as exc:
            raise MCPServerUnavailable("oauth_token_refresh_failed") from exc
        new_secret = serialize_secret_blob(merge_tokens(blob, tokens))
        await self.repository.set_secret(
            integration.owner_id, integration.id, new_secret
        )
        if integration.secret_ref is None:
            updated = integration.model_copy(
                update={
                    "secret_ref": f"secret://mcp/{integration.id}",
                    "updated_at": _utc_now(),
                }
            )
            await self.repository.update_integration(updated)
        return new_secret

    async def discover(
        self, integration: Integration, config: object
    ) -> list[dict[str, object]]:
        """Discover tools via the configured transport when available."""
        transport = await self._transport(integration)
        if transport is None:
            return []
        if getattr(transport, "supports_list_tools_bypass", False):
            bypass_transport = cast(Any, transport)
            return await bypass_transport.list_tools(bypass_cache=True)
        return await transport.list_tools()

    async def discover_widgets(
        self, integration: Integration, config: object
    ) -> list[dict[str, object]]:
        transport = await self._transport(integration)
        if transport is None:
            return []
        try:
            return await transport.list_widgets()
        except Exception as exc:  # noqa: BLE001 - optional MCP capability.
            logger.info(
                "mcp_widget_discovery_unavailable integration_id=%s code=%s",
                integration.id,
                _safe_exception_code(exc),
            )
            return []

    async def discover_prompts(
        self, integration: Integration, config: object
    ) -> list[dict[str, object]]:
        del config
        try:
            transport = await self._transport(integration)
            if transport is None:
                return []
            method = getattr(transport, "list_prompts", None)
            if method is None:
                return []
            return await method()
        except Exception as exc:  # noqa: BLE001 - optional MCP capability.
            logger.info(
                "mcp_prompt_discovery_unavailable integration_id=%s code=%s",
                integration.id,
                _safe_exception_code(exc),
            )
            return []

    async def discover_resources(
        self, integration: Integration, config: object
    ) -> list[dict[str, object]]:
        del config
        try:
            transport = await self._transport(integration)
            if transport is None:
                return []
            method = getattr(transport, "list_resources", None)
            if method is None:
                return []
            return await method()
        except Exception as exc:  # noqa: BLE001 - optional MCP capability.
            logger.info(
                "mcp_resource_discovery_unavailable integration_id=%s code=%s",
                integration.id,
                _safe_exception_code(exc),
            )
            return []

    async def discover_resource_templates(
        self, integration: Integration, config: object
    ) -> list[dict[str, object]]:
        del config
        try:
            transport = await self._transport(integration)
            if transport is None:
                return []
            method = getattr(transport, "list_resource_templates", None)
            if method is None:
                return []
            return await method()
        except Exception as exc:  # noqa: BLE001 - optional MCP capability.
            logger.info(
                "mcp_resource_template_discovery_unavailable integration_id=%s code=%s",
                integration.id,
                _safe_exception_code(exc),
            )
            return []

    async def call_tool(
        self,
        owner_id: UUID,
        integration_id: UUID,
        name: str,
        arguments: dict[str, object],
        *,
        expected_integration: Integration | None = None,
        expected_tool: IntegrationTool | None = None,
        expected_effect: Effect | None = None,
    ) -> JsonValue | MCPToolErrorResult:
        """Invoke one tool on an active integration; fail closed when disabled.

        Pre-dispatch failures (repository, integration state, transport setup)
        become ``ToolError`` because no external effect occurred. Exceptions
        raised by ``transport.call_tool`` are left untouched so the tool service
        records an unknown outcome after dispatch.
        """
        try:
            integration = await self.repository.get_integration(
                owner_id, integration_id
            )
        except IntegrationMissing:
            raise
        except Exception as exc:  # noqa: BLE001 - pre-dispatch store outage.
            raise unavailable_tool_error(exc) from None
        if not integration.enabled:
            raise MCPServerUnavailable("integration_disabled")
        if name in self._schema_invalid.get(integration_id, frozenset()):
            raise ToolError("tool_schema_invalid", 422)
        if expected_integration is not None and integration_definition_changed(
            expected_integration, integration
        ):
            raise MCPServerUnavailable("integration_changed")
        if expected_tool is not None and (
            expected_tool.integration_id != integration_id or expected_tool.name != name
        ):
            raise ToolDefinitionChanged()
        _validate_mail_account_scope(integration, name, arguments)
        slots = self._slots.get(integration_id)
        if slots is None:
            stdio = integration.kind is IntegrationKind.MCP_STDIO
            slots = asyncio.Semaphore(1 if stdio else self._max_concurrency)
            self._slots[integration_id] = slots
        queued = slots.locked()
        async with slots:
            try:
                if queued:
                    integration = await self._recheck_integration(
                        owner_id, integration_id, integration
                    )
                try:
                    transport = await self._transport(integration)
                except IntegrationTransportDenied as exc:
                    raise ToolError(exc.code, 403) from None
                except TransportUnavailable as exc:
                    raise ToolError(str(exc) or "tool_unavailable", 503) from None
                if transport is None:
                    raise ToolError("tool_unavailable", 503)
                # Re-check after transport preparation (e.g. OAuth token refresh)
                # and immediately before dispatch so concurrent mutation fails
                # closed.
                integration, tools = await self._recheck_snapshot(
                    owner_id, integration_id, integration
                )
                current_tool = self._check_tool_snapshot(
                    integration,
                    tools,
                    name,
                    expected_tool=expected_tool,
                    expected_effect=expected_effect,
                )
                _validate_mail_account_scope(integration, name, arguments)
            except ToolError, MCPServerUnavailable, IntegrationMissing:
                raise
            except Exception as exc:  # noqa: BLE001 - pre-dispatch store outage.
                raise unavailable_tool_error(exc) from None
            try:
                if getattr(transport, "supports_tool_schema", False):
                    schema_transport = cast(Any, transport)
                    raw_outcome = await schema_transport.call_tool(
                        name,
                        arguments,
                        tool_schema=(
                            current_tool.input_schema
                            if current_tool is not None
                            else None
                        ),
                    )
                else:
                    raw_outcome = await transport.call_tool(name, arguments)
                outcome = coerce_tool_outcome(raw_outcome)
                if outcome.is_error:
                    return MCPToolErrorResult(
                        content=bound_content_blocks(list(outcome.content))
                    )
                if outcome.has_structured_content:
                    if (
                        current_tool is not None
                        and current_tool.output_schema is not None
                    ):
                        try:
                            validate_instance(
                                outcome.structured_content,
                                current_tool.output_schema,
                            )
                        except ValueError:
                            raise ToolOutputInvalid() from None
                    return cast(JsonValue, outcome.structured_content)
                if (
                    current_tool is not None
                    and current_tool.output_schema is not None
                ):
                    raise ToolOutputInvalid() from None
                return cast(
                    JsonValue,
                    {"content": [dict(block) for block in outcome.content]},
                )
            except MCPInputRequired:
                raise ToolInputRequired() from None
            except TransportUnavailable as exc:
                raise MCPServerUnavailable(
                    exc.code or "tool_unavailable"
                ) from exc

    async def _recheck_integration(
        self,
        owner_id: UUID,
        integration_id: UUID,
        previous: Integration,
    ) -> Integration:
        try:
            current = await self.repository.get_integration(owner_id, integration_id)
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        if not current.enabled:
            raise MCPServerUnavailable("integration_disabled")
        if integration_definition_changed(previous, current):
            raise MCPServerUnavailable("integration_changed")
        return current

    async def _recheck_snapshot(
        self,
        owner_id: UUID,
        integration_id: UUID,
        previous: Integration,
    ) -> tuple[Integration, list[IntegrationTool]]:
        try:
            current = await self.repository.get_integration(owner_id, integration_id)
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        if not current.enabled:
            raise MCPServerUnavailable("integration_disabled")
        if integration_definition_changed(previous, current):
            raise MCPServerUnavailable("integration_changed")
        try:
            tools = await self.repository.list_tools(owner_id, integration_id)
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        return current, tools

    def _check_tool_snapshot(
        self,
        integration: Integration,
        tools: list[IntegrationTool],
        name: str,
        *,
        expected_tool: IntegrationTool | None,
        expected_effect: Effect | None,
    ) -> IntegrationTool | None:
        """Re-check stored tool state immediately before the transport call."""
        current = next((item for item in tools if item.name == name), None)
        if current is None:
            # Legacy direct transport calls with no stored tool metadata remain
            # unchanged; catalog callers always pass expected_tool.
            if expected_tool is not None or expected_effect is not None or tools:
                raise ToolDisabled()
            return None
        if current.input_schema is None:
            raise ToolError("tool_schema_invalid", 422)
        if not current.enabled:
            raise ToolDisabled()
        if expected_tool is not None and tool_definition_changed(
            expected_tool, current
        ):
            raise ToolDefinitionChanged()
        if expected_tool is not None or expected_effect is not None:
            current_effect = classify_tool_effect(
                integration, current.name, current.effect
            )
            snapshot_effect = expected_effect
            if snapshot_effect is None and expected_tool is not None:
                snapshot_effect = classify_tool_effect(
                    integration, expected_tool.name, expected_tool.effect
                )
            if current_effect != snapshot_effect:
                raise ToolDefinitionChanged()
        return current

    async def connector(self, integration: Integration) -> None:
        """Default connection hook; transport adapters override this."""
        del integration

    def _check_transport(
        self,
        kind: IntegrationKind,
        endpoint: str | None,
        command: str | None,
        cwd: str | None = None,
        auth_type: MCPServerAuthType = MCPServerAuthType.NONE,
        oauth2_token_url: str | None = None,
        *,
        cwd_validator: Callable[
            [str, frozenset[str]], object
        ] = validate_cwd_registration,
    ) -> None:
        if kind is IntegrationKind.MCP_STDIO:
            if command is None or command not in self.command_allowlist:
                raise IntegrationTransportDenied("command_not_allowed")
            if cwd is not None:
                try:
                    cwd_validator(cwd, self.cwd_allowlist)
                except ValueError:
                    raise IntegrationTransportDenied("cwd_not_allowed") from None
            if auth_type is not MCPServerAuthType.NONE:
                raise IntegrationTransportDenied("auth_not_allowed")
        elif kind is IntegrationKind.MCP_HTTP:
            if endpoint is None:
                raise IntegrationTransportDenied("endpoint_not_allowed")
            _host(endpoint)
            if cwd is not None:
                raise IntegrationTransportDenied("cwd_not_allowed")
            if auth_type is MCPServerAuthType.OAUTH2 and oauth2_token_url is not None:
                _host(oauth2_token_url)
        else:
            if cwd is not None:
                raise IntegrationTransportDenied("cwd_not_allowed")
            if auth_type is not MCPServerAuthType.NONE:
                raise IntegrationTransportDenied("auth_not_allowed")

    async def register(
        self,
        owner_id: UUID,
        data: IntegrationCreate,
        *,
        source: IntegrationSource = IntegrationSource.USER,
        allow_mail_managed: bool = False,
    ) -> Integration:
        if not allow_mail_managed and "mail_mcp" in data.config_schema:
            raise IntegrationTransportDenied("mail_mcp_managed_fields_immutable")
        auth_header = _normalize_auth_text(data.auth_header)
        auth_query_param = _normalize_auth_text(data.auth_query_param)
        oauth2_authorization_url = _normalize_auth_text(data.oauth2_authorization_url)
        oauth2_token_url = _normalize_auth_text(data.oauth2_token_url)
        oauth2_client_id = _normalize_auth_text(data.oauth2_client_id)
        oauth2_scope = _normalize_auth_text(data.oauth2_scope)
        self._check_transport(
            data.kind,
            data.endpoint,
            data.command,
            data.cwd,
            data.auth_type,
            oauth2_token_url,
        )
        now = _utc_now()
        integration_id = uuid4()
        secret = data.secret.strip() if data.secret else None
        if (
            data.auth_type is MCPServerAuthType.OAUTH2
            and data.oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE
        ):
            blob: dict[str, object] = {}
            if secret:
                blob["client_secret"] = secret
            secret_value = serialize_secret_blob(blob) if blob else None
        else:
            secret_value = secret
        secret_ref = f"secret://mcp/{integration_id}" if secret_value else None
        integration = Integration(
            id=integration_id,
            owner_id=owner_id,
            label=data.label,
            kind=data.kind,
            source=source,
            endpoint=data.endpoint,
            command=data.command,
            args=data.args,
            cwd=data.cwd,
            secret_ref=secret_ref,
            auth_type=data.auth_type,
            auth_header=auth_header,
            auth_query_param=auth_query_param,
            oauth2_flow=data.oauth2_flow,
            oauth2_authorization_url=oauth2_authorization_url,
            oauth2_token_url=oauth2_token_url,
            oauth2_client_id=oauth2_client_id,
            oauth2_scope=oauth2_scope,
            enabled=data.enabled,
            config_schema=dict(data.config_schema),
            created_at=now,
            updated_at=now,
        )
        created = await self.repository.create_integration(integration)
        if secret_value:
            try:
                await self.repository.set_secret(owner_id, created.id, secret_value)
            except Exception:
                await self.repository.delete_integration(owner_id, created.id)
                raise
        created, _ = await self._ensure_oauth_configuration(
            created, discover_scope=True
        )
        if created.enabled:
            created = await self._refresh(created)
        return created

    async def get(self, owner_id: UUID, integration_id: UUID) -> Integration:
        return await self.repository.get_integration(owner_id, integration_id)

    async def list_integrations(self, owner_id: UUID) -> list[Integration]:
        return await self.repository.list_integrations(owner_id)

    def _resolve_secret_update(
        self,
        current: Integration,
        updated: Integration,
        new_secret: str | None,
        clear_secret: bool,
        previous_secret: str | None,
    ) -> tuple[bool, str | None]:
        """Return (write_secret, value). value=None deletes the stored secret."""
        if new_secret is not None:
            if (
                updated.auth_type is MCPServerAuthType.OAUTH2
                and updated.oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE
            ):
                return True, serialize_secret_blob({"client_secret": new_secret})
            return True, new_secret
        if clear_secret:
            return True, None
        current_oauth_code = (
            current.auth_type is MCPServerAuthType.OAUTH2
            and current.oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE
        )
        updated_oauth_code = (
            updated.auth_type is MCPServerAuthType.OAUTH2
            and updated.oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE
        )
        if updated_oauth_code:
            if current_oauth_code:
                return False, None
            if previous_secret:
                return True, serialize_secret_blob({"client_secret": previous_secret})
            return False, None
        if (
            updated.auth_type is MCPServerAuthType.OAUTH2
            and updated.oauth2_flow is OAuth2Flow.CLIENT_CREDENTIALS
        ):
            if current_oauth_code:
                client_secret = client_secret_from_blob(
                    parse_secret_blob(previous_secret)
                )
                return True, client_secret
            return False, None
        if current_oauth_code and updated.auth_type in {
            MCPServerAuthType.BEARER,
            MCPServerAuthType.HEADER,
            MCPServerAuthType.QUERY,
        }:
            raise IntegrationTransportDenied("secret_required")
        return False, None

    async def update(
        self,
        owner_id: UUID,
        integration_id: UUID,
        patch: IntegrationUpdate,
        *,
        preserve_bundled: bool = False,
        config_schema: dict[str, object] | None = None,
        allow_mail_managed: bool = False,
    ) -> Integration:
        current = await self.repository.get_integration(owner_id, integration_id)
        if _is_mail_mcp(current) and not allow_mail_managed:
            managed_fields = {
                "kind",
                "endpoint",
                "command",
                "args",
                "cwd",
                "secret",
                "clear_secret",
                "auth_kind",
                "auth_type",
                "auth_header",
                "auth_query_param",
                "auth_scheme",
                "oauth2_flow",
                "oauth2_authorize_url",
                "oauth2_authorization_url",
                "oauth2_token_url",
                "oauth2_client_id",
                "oauth2_scopes",
                "oauth2_scope",
            }
            if patch.model_fields_set & managed_fields:
                raise IntegrationTransportDenied(
                    "mail_mcp_managed_fields_immutable"
                )
        updates = patch.model_dump(exclude_unset=True, exclude_none=True)
        secret_raw = updates.pop("secret", None)
        clear_secret = bool(updates.pop("clear_secret", False))
        secret = (
            secret_raw.strip()
            if isinstance(secret_raw, str) and secret_raw.strip()
            else None
        )
        for field in (
            "auth_header",
            "auth_query_param",
            "oauth2_authorization_url",
            "oauth2_token_url",
            "oauth2_client_id",
            "oauth2_scope",
        ):
            if field in updates:
                updates[field] = _normalize_auth_text(updates[field])
        apply_config_schema = allow_mail_managed and config_schema is not None
        if (
            not updates
            and secret is None
            and not clear_secret
            and not apply_config_schema
        ):
            return current
        previous_secret = await self.repository.get_secret(owner_id, integration_id)
        changes: dict[str, object] = dict(updates)
        if apply_config_schema:
            changes["config_schema"] = config_schema
        if (
            not preserve_bundled
            and current.source is IntegrationSource.BUNDLED
            and any(
                field in updates and updates[field] != getattr(current, field)
                for field in ("endpoint", "command", "args", "cwd")
            )
        ):
            # Re-pointing a bundled integration revokes trusted BUNDLED provenance.
            changes["source"] = IntegrationSource.USER
        changes["updated_at"] = _utc_now()
        updated = current.model_copy(update=changes)
        should_write_secret, new_secret_value = self._resolve_secret_update(
            current, updated, secret, clear_secret, previous_secret
        )
        if should_write_secret:
            updated = updated.model_copy(
                update={
                    "secret_ref": (
                        f"secret://mcp/{current.id}"
                        if new_secret_value is not None
                        else None
                    )
                }
            )
        try:
            validate_mcp_auth(
                updated.auth_type,
                auth_header=updated.auth_header,
                auth_query_param=updated.auth_query_param,
                oauth2_flow=updated.oauth2_flow,
                oauth2_authorization_url=updated.oauth2_authorization_url,
                oauth2_token_url=updated.oauth2_token_url,
                oauth2_client_id=updated.oauth2_client_id,
                has_secret=updated.has_secret,
            )
        except ValueError as exc:
            raise IntegrationTransportDenied(str(exc)) from exc
        transport_fields = {
            "endpoint",
            "command",
            "args",
            "cwd",
            "auth_type",
            "auth_header",
            "auth_query_param",
            "oauth2_flow",
            "oauth2_authorization_url",
            "oauth2_token_url",
            "oauth2_client_id",
        }
        transport_changed = (
            should_write_secret
            or updated.enabled != current.enabled
            or updated.config_schema != current.config_schema
            or any(
                field in updates
                and getattr(updated, field) != getattr(current, field)
                for field in transport_fields | {"oauth2_scope"}
            )
        )
        if updated.enabled or transport_fields & updates.keys():
            self._check_transport(
                updated.kind,
                updated.endpoint,
                updated.command,
                updated.cwd,
                updated.auth_type,
                updated.oauth2_token_url,
            )
        if should_write_secret:
            if new_secret_value is not None:
                await self.repository.set_secret(
                    owner_id, integration_id, new_secret_value
                )
            else:
                await self.repository.delete_secret(owner_id, integration_id)
        try:
            stored = await self.repository.update_integration(updated)
        except Exception:
            if should_write_secret:
                if previous_secret is not None:
                    await self.repository.set_secret(
                        owner_id, integration_id, previous_secret
                    )
                else:
                    await self.repository.delete_secret(owner_id, integration_id)
            raise
        if transport_changed:
            close_integration_transport(stored)
        stored, _ = await self._ensure_oauth_configuration(stored, discover_scope=True)
        if stored.enabled:
            stored = await self._refresh(stored)
        return stored

    async def remove(self, owner_id: UUID, integration_id: UUID) -> None:
        integration = await self.repository.get_integration(
            owner_id, integration_id
        )
        await self.repository.delete_integration(owner_id, integration_id)
        await self.repository.delete_secret(owner_id, integration_id)
        close_integration_transport(integration)
        self._schema_invalid.pop(integration_id, None)

    async def start_oauth(
        self, owner_id: UUID, integration_id: UUID, redirect_uri: str
    ) -> str:
        integration = await self.repository.get_integration(owner_id, integration_id)
        if (
            integration.kind is not IntegrationKind.MCP_HTTP
            or integration.auth_type is not MCPServerAuthType.OAUTH2
            or integration.oauth2_flow is not OAuth2Flow.AUTHORIZATION_CODE
        ):
            raise IntegrationTransportDenied("oauth_not_configured")
        integration, discovery = await self._ensure_oauth_configuration(
            integration,
            redirect_uri=redirect_uri,
            raise_errors=True,
            discover_scope=True,
            verify_issuer=True,
        )
        if (
            not integration.oauth2_token_url
            or not integration.oauth2_authorization_url
            or not integration.oauth2_client_id
        ):
            raise IntegrationTransportDenied("oauth_not_configured")
        self._check_transport(
            integration.kind,
            integration.endpoint,
            integration.command,
            integration.cwd,
            integration.auth_type,
            integration.oauth2_token_url,
        )
        issuer: str | None = None
        issuer_required = False
        if discovery is not None:
            issuer = discovery.issuer
            issuer_required = discovery.authorization_response_iss_parameter_supported
        else:
            issuer, issuer_required = self._stored_oauth_issuer(integration)
        state, verifier = self._oauth_states.create(
            owner_id,
            integration_id,
            redirect_uri,
            issuer=issuer,
            issuer_required=issuer_required,
        )
        try:
            return build_authorization_url(
                integration,
                redirect_uri=redirect_uri,
                state=state,
                code_challenge=pkce_challenge(verifier),
            )
        except ValueError as exc:
            raise IntegrationTransportDenied(str(exc)) from exc

    async def complete_oauth(
        self,
        state: str,
        code: str,
        *,
        issuer_claim: str | None = None,
    ) -> Integration:
        """Finish a pending authorization from its single-use state.

        The owner comes from the server-side pending authorization, not from a
        request session: the callback is reached by a cross-site IdP redirect
        that cannot carry the SameSite=strict owner session.
        """
        pending = self._oauth_states.consume(state)
        if pending is None:
            raise IntegrationTransportDenied("oauth_state_invalid")
        owner_id = pending.owner_id
        if pending.issuer is not None:
            if pending.issuer_required and issuer_claim is None:
                raise IntegrationTransportDenied("oauth_state_invalid")
            if issuer_claim is not None and issuer_claim != pending.issuer:
                raise IntegrationTransportDenied("oauth_state_invalid")
        integration = await self.repository.get_integration(
            owner_id, pending.integration_id
        )
        if (
            integration.kind is not IntegrationKind.MCP_HTTP
            or integration.auth_type is not MCPServerAuthType.OAUTH2
            or integration.oauth2_flow is not OAuth2Flow.AUTHORIZATION_CODE
        ):
            raise IntegrationTransportDenied("oauth_not_configured")
        secret = await self.repository.get_secret(owner_id, integration.id)
        blob = parse_secret_blob(secret)
        try:
            tokens = await exchange_authorization_code(
                integration,
                code=code,
                redirect_uri=pending.redirect_uri,
                code_verifier=pending.verifier,
                client_secret=client_secret_from_blob(blob),
                transport=self._oauth_http_transport,
                timeout=self._oauth_timeout_seconds,
                validator=self._validator,
            )
        except Exception as exc:
            raise IntegrationTransportDenied("oauth_exchange_failed") from exc
        merged = merge_tokens(blob, tokens)
        await self.repository.set_secret(
            owner_id, integration.id, serialize_secret_blob(merged)
        )
        updated = integration.model_copy(
            update={
                "secret_ref": f"secret://mcp/{integration.id}",
                "updated_at": _utc_now(),
            }
        )
        stored = await self.repository.update_integration(updated)
        if stored.enabled:
            stored = await self._refresh(stored)
        return stored

    async def refresh(self, owner_id: UUID, integration_id: UUID) -> Integration:
        """Re-read an enabled integration's manifest (tools and widgets)."""
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled:
            raise MCPServerUnavailable("integration_disabled")
        await self.connector(integration)
        integration = await self._refresh(integration)
        return integration

    async def connect(self, owner_id: UUID, integration_id: UUID) -> Integration:
        """Connect and refresh an integration (compatibility alias)."""
        return await self.refresh(owner_id, integration_id)

    async def snapshot(
        self, owner_id: UUID, integration_id: UUID
    ) -> tuple[Integration, list[IntegrationTool]]:
        """Fetch one integration and its tool snapshot with minimal reads."""
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled:
            return integration, []
        tools = await self.repository.list_tools(owner_id, integration_id)
        return integration, tools

    async def tools_for(self, integration: Integration) -> list[IntegrationTool]:
        if not integration.enabled:
            return []
        return await self.repository.list_tools(integration.owner_id, integration.id)

    async def list_tools(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationTool]:
        """List an integration's tools with their classified effect.

        Stored ``integration_tool.effect`` rows may predate ``USER_MCP``
        classification (for example legacy ``server_read`` rows), so the
        listed tools project ``classify_tool_effect`` without rewriting the
        stored rows. Raw stored rows stay available through ``snapshot`` and
        ``repository.list_tools`` for revalidation comparisons.
        """
        integration, tools = await self.snapshot(owner_id, integration_id)
        projected: list[IntegrationTool] = []
        for tool in tools:
            effect = classify_tool_effect(integration, tool.name, tool.effect)
            if effect == tool.effect:
                projected.append(tool)
            else:
                projected.append(tool.model_copy(update={"effect": effect}))
        return projected

    async def list_widgets(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[WidgetSpec]:
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled:
            return []
        return await self.repository.list_widgets(owner_id, integration_id)

    async def snapshot_prompts(
        self, owner_id: UUID, integration_id: UUID
    ) -> tuple[Integration, list[IntegrationPrompt]]:
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled:
            return integration, []
        return integration, await self.repository.list_prompts(
            owner_id, integration_id
        )

    async def snapshot_resources(
        self, owner_id: UUID, integration_id: UUID
    ) -> tuple[
        Integration,
        list[IntegrationResource],
        list[IntegrationResourceTemplate],
    ]:
        integration = await self.repository.get_integration(owner_id, integration_id)
        if not integration.enabled:
            return integration, [], []
        return (
            integration,
            await self.repository.list_resources(owner_id, integration_id),
            await self.repository.list_resource_templates(owner_id, integration_id),
        )

    async def prompts_for(self, integration: Integration) -> list[IntegrationPrompt]:
        if not integration.enabled:
            return []
        return await self.repository.list_prompts(integration.owner_id, integration.id)

    async def resources_for(
        self, integration: Integration
    ) -> tuple[list[IntegrationResource], list[IntegrationResourceTemplate]]:
        if not integration.enabled:
            return [], []
        return (
            await self.repository.list_resources(integration.owner_id, integration.id),
            await self.repository.list_resource_templates(
                integration.owner_id, integration.id
            ),
        )

    async def list_prompts(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationPrompt]:
        _, prompts = await self.snapshot_prompts(owner_id, integration_id)
        return prompts

    async def list_resources(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationResource]:
        _, resources, _ = await self.snapshot_resources(owner_id, integration_id)
        return resources

    async def list_resource_templates(
        self, owner_id: UUID, integration_id: UUID
    ) -> list[IntegrationResourceTemplate]:
        _, _, templates = await self.snapshot_resources(owner_id, integration_id)
        return templates

    @asynccontextmanager
    async def _primitive_transport(
        self,
        owner_id: UUID,
        integration_id: UUID,
        integration: Integration,
    ) -> AsyncGenerator[tuple[Integration, MCPTransport]]:
        slots = self._slots.get(integration_id)
        if slots is None:
            stdio = integration.kind is IntegrationKind.MCP_STDIO
            slots = asyncio.Semaphore(1 if stdio else self._max_concurrency)
            self._slots[integration_id] = slots
        queued = slots.locked()
        async with slots:
            if queued:
                integration = await self._recheck_integration(
                    owner_id, integration_id, integration
                )
            try:
                transport = await self._transport(integration)
            except IntegrationTransportDenied as exc:
                raise ToolError(exc.code, 403) from None
            except TransportUnavailable as exc:
                raise ToolError(str(exc) or "tool_unavailable", 503) from None
            if transport is None:
                raise ToolError("tool_unavailable", 503)
            yield integration, transport

    async def _recheck_prompt_snapshot(
        self,
        owner_id: UUID,
        integration_id: UUID,
        previous: Integration,
    ) -> tuple[Integration, list[IntegrationPrompt]]:
        try:
            current = await self.repository.get_integration(owner_id, integration_id)
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        if not current.enabled:
            raise MCPServerUnavailable("integration_disabled")
        if integration_definition_changed(previous, current):
            raise MCPServerUnavailable("integration_changed")
        try:
            prompts = await self.repository.list_prompts(owner_id, integration_id)
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        return current, prompts

    async def _recheck_resource_snapshot(
        self,
        owner_id: UUID,
        integration_id: UUID,
        previous: Integration,
    ) -> tuple[
        Integration,
        list[IntegrationResource],
        list[IntegrationResourceTemplate],
    ]:
        try:
            current = await self.repository.get_integration(owner_id, integration_id)
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        if not current.enabled:
            raise MCPServerUnavailable("integration_disabled")
        if integration_definition_changed(previous, current):
            raise MCPServerUnavailable("integration_changed")
        try:
            resources = await self.repository.list_resources(
                owner_id, integration_id
            )
            templates = await self.repository.list_resource_templates(
                owner_id, integration_id
            )
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        return current, resources, templates

    @staticmethod
    def _match_resource(
        uri: str,
        resources: list[IntegrationResource],
        templates: list[IntegrationResourceTemplate],
    ) -> tuple[str, IntegrationResource | IntegrationResourceTemplate] | None:
        for resource in resources:
            if resource.uri == uri:
                return "resource", resource
        for template in templates:
            if resource_template_matches(template.uri_template, uri):
                return "template", template
        return None

    async def get_prompt(
        self,
        owner_id: UUID,
        integration_id: UUID,
        name: str,
        arguments: Mapping[str, object],
        *,
        expected_integration: Integration | None = None,
        expected_prompt: IntegrationPrompt | None = None,
    ) -> dict[str, object]:
        try:
            integration = await self.repository.get_integration(
                owner_id, integration_id
            )
        except IntegrationMissing:
            raise
        except Exception as exc:  # noqa: BLE001 - pre-dispatch store outage.
            raise unavailable_tool_error(exc) from None
        if not integration.enabled:
            raise MCPServerUnavailable("integration_disabled")
        if expected_integration is not None and integration_definition_changed(
            expected_integration, integration
        ):
            raise MCPServerUnavailable("integration_changed")
        try:
            prompts = await self.repository.list_prompts(owner_id, integration_id)
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        except Exception as exc:  # noqa: BLE001 - pre-dispatch store outage.
            raise unavailable_tool_error(exc) from None
        current_prompt = next((item for item in prompts if item.name == name), None)
        if current_prompt is None:
            if expected_prompt is None:
                raise ToolError("invalid_arguments", 422)
            raise ToolDisabled()
        if not current_prompt.enabled:
            raise ToolDisabled()
        if expected_prompt is not None and prompt_definition_changed(
            expected_prompt, current_prompt
        ):
            raise ToolDefinitionChanged()
        validated = validate_prompt_arguments(current_prompt, arguments)
        async with self._primitive_transport(
            owner_id, integration_id, integration
        ) as (current, transport):
            try:
                current, prompts = await self._recheck_prompt_snapshot(
                    owner_id, integration_id, current
                )
            except ToolError, MCPServerUnavailable, IntegrationMissing:
                raise
            except Exception as exc:  # noqa: BLE001 - pre-dispatch store outage.
                raise unavailable_tool_error(exc) from None
            current_prompt = next(
                (item for item in prompts if item.name == name), None
            )
            if current_prompt is None or not current_prompt.enabled:
                raise ToolDisabled()
            if expected_prompt is not None and prompt_definition_changed(
                expected_prompt, current_prompt
            ):
                raise ToolDefinitionChanged()
            validated = validate_prompt_arguments(current_prompt, arguments)
            try:
                result = await transport.get_prompt(name, validated)
            except MCPInputRequired:
                raise ToolInputRequired() from None
            except TransportUnavailable as exc:
                raise MCPServerUnavailable(
                    exc.code or "tool_unavailable"
                ) from exc
            return result.as_dict()

    async def read_resource(
        self,
        owner_id: UUID,
        integration_id: UUID,
        uri: str,
        *,
        expected_integration: Integration | None = None,
        expected_resources: tuple[IntegrationResource, ...] | None = None,
        expected_templates: tuple[IntegrationResourceTemplate, ...] | None = None,
    ) -> dict[str, object]:
        try:
            integration = await self.repository.get_integration(
                owner_id, integration_id
            )
        except IntegrationMissing:
            raise
        except Exception as exc:  # noqa: BLE001 - pre-dispatch store outage.
            raise unavailable_tool_error(exc) from None
        if not integration.enabled:
            raise MCPServerUnavailable("integration_disabled")
        if expected_integration is not None and integration_definition_changed(
            expected_integration, integration
        ):
            raise MCPServerUnavailable("integration_changed")
        try:
            resources = await self.repository.list_resources(owner_id, integration_id)
            templates = await self.repository.list_resource_templates(
                owner_id, integration_id
            )
        except IntegrationMissing:
            raise MCPServerUnavailable("integration_disabled") from None
        except Exception as exc:  # noqa: BLE001 - pre-dispatch store outage.
            raise unavailable_tool_error(exc) from None
        match = self._match_resource(uri, resources, templates)
        if match is None:
            raise ToolError("resource_scope_denied", 403)
        kind, target = match
        if not target.enabled:
            raise ToolDisabled()
        if expected_resources is not None or expected_templates is not None:
            if kind == "resource":
                if expected_resources is None or target not in expected_resources:
                    raise ToolDefinitionChanged()
            elif expected_templates is None or target not in expected_templates:
                raise ToolDefinitionChanged()
        async with self._primitive_transport(
            owner_id, integration_id, integration
        ) as (current, transport):
            try:
                current, resources, templates = await self._recheck_resource_snapshot(
                    owner_id, integration_id, current
                )
            except ToolError, MCPServerUnavailable, IntegrationMissing:
                raise
            except Exception as exc:  # noqa: BLE001 - pre-dispatch store outage.
                raise unavailable_tool_error(exc) from None
            current_match = self._match_resource(uri, resources, templates)
            if current_match is None:
                raise ToolError("resource_scope_denied", 403)
            current_kind, current_target = current_match
            if not current_target.enabled:
                raise ToolDisabled()
            if current_kind != kind or current_target != target:
                raise ToolDefinitionChanged()
            try:
                result = await transport.read_resource(uri)
            except MCPInputRequired:
                raise ToolInputRequired() from None
            except TransportUnavailable as exc:
                raise MCPServerUnavailable(
                    exc.code or "tool_unavailable"
                ) from exc
            return result.as_dict()

    async def _refresh(self, integration: Integration) -> Integration:
        """Discover tools and widgets, then refresh neutral matched widgets."""
        integration, _ = await self._ensure_oauth_configuration(integration)
        logger.info("%s refresh start", _safe_log_text(integration.label))
        try:
            raw_tools = await self.discover(integration, integration.config_schema)
        except Exception as exc:
            cause = exc.__cause__
            cause_code = (
                _safe_exception_code(cause) if cause is not None else ""
            )
            http_status = getattr(exc, "http_status", None)
            logger.warning(
                "%s refresh failed integration_id=%s code=%s cause=%s http_status=%s",
                _safe_log_text(integration.label),
                integration.id,
                _safe_exception_code(exc),
                cause_code,
                http_status if isinstance(http_status, int) else "",
            )
            raise MCPServerUnavailable("discovery_failed") from exc
        tools: list[IntegrationTool] = []
        rejected_schemas: set[str] = set()
        for item in raw_tools:
            raw_name = item.get("name")
            name = raw_name if isinstance(raw_name, str) else ""
            if not name:
                logger.warning(
                    "mcp_tool_rejected integration_id=%s tool=%r code=invalid_name",
                    integration.id,
                    _safe_log_text(raw_name),
                )
                continue
            # The MCP schema is an external spec consumed as-is (ADR-017): it is
            # never validated or rejected as a condition for using the tool.
            input_schema = accept_tool_schema(item.get("inputSchema"))
            if input_schema is None:
                input_schema = {"type": "object"}
            properties = input_schema.get("properties")
            if isinstance(properties, Mapping) and "resource_id" in properties:
                rejected_schemas.add(name)
                logger.warning(
                    "mcp_tool_rejected integration_id=%s tool=%r code=reserved_property",
                    integration.id,
                    _safe_log_text(name),
                )
                continue
            output_schema = accept_tool_schema(item.get("outputSchema"))
            raw_description = item.get("description", "")
            description = (
                raw_description[:MAX_TOOL_DESCRIPTION_CHARS]
                if isinstance(raw_description, str)
                else ""
            )
            try:
                meta = item.get("_meta")
                reported_effect = (
                    meta.get(PDA_META_TOOL_EFFECT)
                    if isinstance(meta, Mapping)
                    and PDA_META_TOOL_EFFECT in meta
                    else item.get("effect")
                )
                tool = IntegrationTool(
                    integration_id=integration.id,
                    name=name,
                    description=description,
                    schema_hash=canonical_hash(
                        {"input": input_schema, "output": output_schema}
                    ),
                    input_schema=input_schema,
                    output_schema=output_schema,
                    effect=classify_tool_effect(
                        integration, name, reported_effect
                    ),
                )
            except ValidationError:
                logger.warning(
                    "mcp_tool_rejected integration_id=%s tool=%r code=invalid_tool",
                    integration.id,
                    _safe_log_text(name),
                )
                continue
            tools.append(tool)
        self._schema_invalid[integration.id] = frozenset(rejected_schemas)
        logger.info(
            "%s list of available tools: %s",
            _safe_log_text(integration.label),
            [_safe_log_text(tool.name) for tool in tools],
        )
        await self.repository.replace_tools(integration.owner_id, integration.id, tools)
        if _widgets_suppressed(integration):
            await self.repository.replace_widgets(
                integration.owner_id, integration.id, []
            )
        else:
            existing = await self.repository.list_widgets(
                integration.owner_id, integration.id
            )
            # Widget support is determined automatically: an MCP that does not
            # implement widgets/list (or whose discovery fails) simply contributes
            # no MCP-declared widgets and does not fail registration or update.
            mcp_widgets: list[WidgetSpec] = []
            try:
                raw_widgets = await self.discover_widgets(
                    integration, integration.config_schema
                )
            except Exception as exc:  # noqa: BLE001 - optional MCP capability.
                logger.info(
                    "mcp_widget_discovery_unavailable integration_id=%s code=%s",
                    integration.id,
                    _safe_exception_code(exc),
                )
            else:
                for item in raw_widgets:
                    try:
                        mcp_widgets.append(validate_widget_spec(item))
                    except ValueError as exc:
                        exception_class, reason = classify_exception(exc)
                        logger.warning(
                            "mcp_widget_definition_rejected integration_id=%s "
                            "exception_class=%s reason=%s",
                            integration.id,
                            exception_class,
                            reason,
                        )
            neutral_widgets = await self._neutral_widgets(
                integration, tools, existing
            )
            mcp_ids = {widget.widget_id for widget in mcp_widgets}
            await self.repository.replace_widgets(
                integration.owner_id,
                integration.id,
                mcp_widgets
                + [
                    widget
                    for widget in neutral_widgets
                    if widget.widget_id not in mcp_ids
                ],
            )
        raw_prompts = await self.discover_prompts(
            integration, integration.config_schema
        )
        prompts = self._parse_prompts(integration, raw_prompts)
        await self.repository.replace_prompts(
            integration.owner_id, integration.id, prompts
        )
        raw_resources = await self.discover_resources(
            integration, integration.config_schema
        )
        resources = self._parse_resources(integration, raw_resources)
        await self.repository.replace_resources(
            integration.owner_id, integration.id, resources
        )
        raw_templates = await self.discover_resource_templates(
            integration, integration.config_schema
        )
        templates = self._parse_resource_templates(integration, raw_templates)
        await self.repository.replace_resource_templates(
            integration.owner_id, integration.id, templates
        )
        logger.info("%s save complete", _safe_log_text(integration.label))
        logger.info("%s refresh complete", _safe_log_text(integration.label))
        return integration

    @staticmethod
    def _parse_prompts(
        integration: Integration, raw_prompts: list[dict[str, object]]
    ) -> list[IntegrationPrompt]:
        prompts: list[IntegrationPrompt] = []
        seen: set[str] = set()
        for item in raw_prompts[:MAX_PROMPTS_COUNT]:
            if not isinstance(item, Mapping):
                continue
            raw_name = item.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            raw_arguments = item.get("arguments")
            if raw_arguments is not None and not isinstance(raw_arguments, list):
                logger.warning(
                    "mcp_prompt_rejected integration_id=%s prompt=%r code=invalid_arguments",
                    integration.id,
                    _safe_log_text(raw_name),
                )
                continue
            if isinstance(raw_arguments, list) and len(raw_arguments) > MAX_PROMPT_ARGUMENTS:
                logger.warning(
                    "mcp_prompt_rejected integration_id=%s prompt=%r code=too_many_arguments",
                    integration.id,
                    _safe_log_text(raw_name),
                )
                continue
            arguments: list[PromptArgument] = []
            invalid = False
            for raw_argument in raw_arguments or []:
                if not isinstance(raw_argument, Mapping):
                    invalid = True
                    break
                argument_name = raw_argument.get("name")
                argument_description = raw_argument.get("description", "")
                required = raw_argument.get("required", False)
                if (
                    not isinstance(argument_name, str)
                    or not isinstance(argument_description, str)
                    or not isinstance(required, bool)
                ):
                    invalid = True
                    break
                try:
                    arguments.append(
                        PromptArgument(
                            name=argument_name,
                            description=argument_description[
                                :MAX_PROMPT_ARGUMENT_DESCRIPTION_CHARS
                            ],
                            required=required,
                        )
                    )
                except ValidationError:
                    invalid = True
                    break
            if invalid:
                logger.warning(
                    "mcp_prompt_rejected integration_id=%s prompt=%r code=invalid_arguments",
                    integration.id,
                    _safe_log_text(raw_name),
                )
                continue
            raw_title = item.get("title", "")
            raw_description = item.get("description", "")
            try:
                prompt = IntegrationPrompt(
                    integration_id=integration.id,
                    name=raw_name,
                    title=(
                        raw_title[:MAX_RESOURCE_NAME_CHARS]
                        if isinstance(raw_title, str)
                        else ""
                    ),
                    description=(
                        raw_description[:MAX_TOOL_DESCRIPTION_CHARS]
                        if isinstance(raw_description, str)
                        else ""
                    ),
                    arguments=tuple(arguments),
                )
            except ValidationError:
                logger.warning(
                    "mcp_prompt_rejected integration_id=%s prompt=%r code=invalid_prompt",
                    integration.id,
                    _safe_log_text(raw_name),
                )
                continue
            if prompt.name in seen:
                continue
            seen.add(prompt.name)
            prompts.append(prompt)
        prompts.sort(key=lambda prompt: prompt.name)
        return prompts

    @staticmethod
    def _parse_resources(
        integration: Integration, raw_resources: list[dict[str, object]]
    ) -> list[IntegrationResource]:
        resources: list[IntegrationResource] = []
        seen: set[str] = set()
        for item in raw_resources[:MAX_RESOURCES_COUNT]:
            if not isinstance(item, Mapping):
                continue
            raw_uri = item.get("uri")
            raw_name = item.get("name")
            if (
                not isinstance(raw_uri, str)
                or not raw_uri.strip()
                or not isinstance(raw_name, str)
                or not raw_name.strip()
            ):
                continue
            raw_title = item.get("title", "")
            raw_description = item.get("description", "")
            raw_mime = item.get("mimeType")
            try:
                resource = IntegrationResource(
                    integration_id=integration.id,
                    uri=raw_uri,
                    name=raw_name,
                    title=(
                        raw_title[:MAX_RESOURCE_NAME_CHARS]
                        if isinstance(raw_title, str)
                        else ""
                    ),
                    description=(
                        raw_description[:MAX_TOOL_DESCRIPTION_CHARS]
                        if isinstance(raw_description, str)
                        else ""
                    ),
                    mime_type=(
                        raw_mime[:128] if isinstance(raw_mime, str) else None
                    ),
                )
            except ValidationError:
                logger.warning(
                    "mcp_resource_rejected integration_id=%s uri=%r code=invalid_resource",
                    integration.id,
                    redact_path(raw_uri[:256]),
                )
                continue
            if resource.uri in seen:
                continue
            seen.add(resource.uri)
            resources.append(resource)
        resources.sort(key=lambda resource: resource.uri)
        return resources

    @staticmethod
    def _parse_resource_templates(
        integration: Integration, raw_templates: list[dict[str, object]]
    ) -> list[IntegrationResourceTemplate]:
        templates: list[IntegrationResourceTemplate] = []
        seen: set[str] = set()
        for item in raw_templates[:MAX_RESOURCE_TEMPLATES_COUNT]:
            if not isinstance(item, Mapping):
                continue
            raw_uri_template = item.get("uriTemplate")
            raw_name = item.get("name")
            if (
                not isinstance(raw_uri_template, str)
                or not raw_uri_template.strip()
                or not isinstance(raw_name, str)
                or not raw_name.strip()
            ):
                continue
            raw_title = item.get("title", "")
            raw_description = item.get("description", "")
            raw_mime = item.get("mimeType")
            try:
                template = IntegrationResourceTemplate(
                    integration_id=integration.id,
                    uri_template=raw_uri_template,
                    name=raw_name,
                    title=(
                        raw_title[:MAX_RESOURCE_NAME_CHARS]
                        if isinstance(raw_title, str)
                        else ""
                    ),
                    description=(
                        raw_description[:MAX_TOOL_DESCRIPTION_CHARS]
                        if isinstance(raw_description, str)
                        else ""
                    ),
                    mime_type=(
                        raw_mime[:128] if isinstance(raw_mime, str) else None
                    ),
                )
            except ValidationError:
                logger.warning(
                    "mcp_resource_template_rejected integration_id=%s template=%r code=invalid_template",
                    integration.id,
                    redact_path(raw_uri_template[:256]),
                )
                continue
            if template.uri_template in seen:
                continue
            seen.add(template.uri_template)
            templates.append(template)
        templates.sort(key=lambda template: template.uri_template)
        return templates

    async def _neutral_widgets(
        self,
        integration: Integration,
        tools: list[IntegrationTool],
        existing: list[WidgetSpec],
    ) -> list[WidgetSpec]:
        """Keep or regenerate one neutral widget per outputSchema tool."""
        previous_by_tool = {
            widget.tool_name: widget
            for widget in existing
            if widget.origin is WidgetOrigin.NEUTRAL and widget.tool_name is not None
        }
        eligible = [
            tool
            for tool in tools
            if tool.enabled
            and tool.input_schema is not None
            and tool.output_schema is not None
        ]
        _WIDGET_LOGGER.emit(
            _WIDGET_TEMPLATE_CANDIDATES_EVENT,
            level=LogLevel.INFO,
            message="list of auto widget generator available tools",
            fields={
                "integration": _safe_log_text(integration.label),
                "tools": [_safe_log_text(tool.name) for tool in eligible],
            },
        )
        result: list[WidgetSpec] = []
        for tool in tools:
            if (
                not tool.enabled
                or tool.input_schema is None
                or tool.output_schema is None
            ):
                continue
            fingerprint = _tool_widget_fingerprint(tool)
            previous = previous_by_tool.get(tool.name)
            if (
                previous is not None
                and previous.enabled
                and previous.schema_fingerprint == fingerprint
                and previous.mode is WidgetMode.TEMPLATE
                and previous.template
            ):
                result.append(
                    previous.model_copy(
                        update={"widget_id": _tool_widget_id(tool.name)}
                    )
                )
                continue
            if self.widget_generator is None:
                await self._record_widget_audit(
                    integration,
                    tool,
                    outcome="failed",
                    code="generator_unavailable",
                    schema_fingerprint=fingerprint,
                )
                continue
            widget_id = _tool_widget_id(tool.name)
            version = previous.version + 1 if previous is not None else 1
            try:
                raw = self.widget_generator(integration, tool)
                if inspect.isawaitable(raw):
                    raw = await raw
            except Exception as exc:  # noqa: BLE001 - generation is best effort.
                exception_class, reason = classify_exception(exc)
                code = exception_class[:64]
                _WIDGET_LOGGER.emit(
                    _WIDGET_TEMPLATE_FAILED_EVENT,
                    level=LogLevel.WARNING,
                    message="tool widget template generation failed",
                    outcome="failed",
                    reason=reason,
                    fields={
                        "integration_id": str(integration.id),
                        "tool": _safe_log_text(tool.name),
                        "code": code,
                        "exception_class": exception_class,
                    },
                )
                await self._record_widget_audit(
                    integration,
                    tool,
                    outcome="failed",
                    code=code,
                    schema_fingerprint=fingerprint,
                )
                continue
            template, usage = _widget_template_result(raw)
            if template is not None:
                _WIDGET_LOGGER.emit(
                    _WIDGET_TEMPLATE_RECEIVED_EVENT,
                    level=LogLevel.INFO,
                    message="raw template received",
                    fields={
                        "integration_id": str(integration.id),
                        "tool": _safe_log_text(tool.name),
                        "widget_id": widget_id,
                        "template_len": len(template),
                    },
                )
            if template is None or not template.strip():
                code = (
                    "generator_unavailable"
                    if raw is None
                    else "empty"
                    if isinstance(raw, str)
                    else "invalid_result"
                )
                _WIDGET_LOGGER.emit(
                    _WIDGET_TEMPLATE_FAILED_EVENT,
                    level=LogLevel.WARNING,
                    message="tool widget template generation failed",
                    outcome="failed",
                    reason=code,
                    fields={
                        "integration_id": str(integration.id),
                        "tool": _safe_log_text(tool.name),
                        "code": code,
                    },
                )
                await self._record_widget_audit(
                    integration,
                    tool,
                    outcome="failed",
                    code=code,
                    schema_fingerprint=fingerprint,
                    usage=usage,
                )
                continue
            try:
                validated = validate_widget_spec(
                    {
                        "widget_id": widget_id,
                        "mode": "template",
                        "template": template,
                        "params_schema": dict(tool.output_schema),
                        "version": version,
                    }
                )
                spec = WidgetSpec(
                    widget_id=validated.widget_id,
                    mode=validated.mode,
                    template=validated.template,
                    params_schema=validated.params_schema,
                    version=validated.version,
                    template_hash=validated.template_hash,
                    enabled=validated.enabled,
                    origin=WidgetOrigin.NEUTRAL,
                    tool_name=tool.name,
                    schema_fingerprint=fingerprint,
                )
            except (TemplateValidationError, ValueError) as exc:
                exception_class, reason = classify_exception(exc)
                message = str(exc)
                code = (
                    message
                    if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", message)
                    else reason
                )
                _WIDGET_LOGGER.emit(
                    _WIDGET_TEMPLATE_FAILED_EVENT,
                    level=LogLevel.WARNING,
                    message="tool widget template generation failed",
                    outcome="failed",
                    reason=code,
                    fields={
                        "integration_id": str(integration.id),
                        "tool": _safe_log_text(tool.name),
                        "code": code,
                        "exception_class": exception_class,
                        "exception_reason": reason,
                    },
                )
                await self._record_widget_audit(
                    integration,
                    tool,
                    outcome="failed",
                    code=code,
                    schema_fingerprint=fingerprint,
                    usage=usage,
                )
                continue
            result.append(spec)
            await self._record_widget_audit(
                integration,
                tool,
                outcome="succeeded",
                code="widget_generated",
                schema_fingerprint=fingerprint,
                template_hash=spec.template_hash,
                usage=usage,
            )
            _WIDGET_LOGGER.emit(
                _WIDGET_TEMPLATE_GENERATED_EVENT,
                level=LogLevel.INFO,
                message="tool widget template generated",
                fields={
                    "integration_id": str(integration.id),
                    "tool": _safe_log_text(tool.name),
                    "widget_id": spec.widget_id,
                    "template_hash": spec.template_hash[:_TEMPLATE_HASH_LOG_CHARS],
                },
            )
        return result

    async def _record_widget_audit(
        self,
        integration: Integration,
        tool: IntegrationTool,
        *,
        outcome: str,
        code: str,
        schema_fingerprint: str,
        template_hash: str | None = None,
        usage: dict[str, JsonValue] | None = None,
    ) -> None:
        if self.widget_audit is None:
            return
        metadata: dict[str, JsonValue] = {
            "outcome": outcome,
            "schema_fingerprint": schema_fingerprint,
            "template_hash": template_hash,
        }
        if usage is not None:
            metadata["usage"] = usage
        audit = ToolAudit(
            schema_version=2,
            event_id=uuid4(),
            call_id=None,
            trace=Trace(
                correlation_id=integration.id,
                request_id=integration.id,
                job_id=integration.id,
            ),
            owner_id=integration.owner_id,
            actor_id=None,
            session_id=None,
            mode="enforce",
            tool_id=f"widget.tool_generation.{tool.name}"[:128],
            resource_hash=None,
            arguments_hash=schema_fingerprint or None,
            policy_version=1,
            event="succeeded" if outcome == "succeeded" else "unknown",
            code=code[:128],
            at=time.time(),
            namespace="widget",
            role="owner",
            source="agent",
            metadata=metadata,
        )
        try:
            recorded = self.widget_audit(audit)
            if inspect.isawaitable(recorded):
                await recorded
        except Exception:  # noqa: BLE001 - audit failure must not fail refresh.
            _WIDGET_LOGGER.emit(
                _WIDGET_TEMPLATE_AUDIT_FAILED_EVENT,
                level=LogLevel.WARNING,
                message="tool widget audit failed",
                outcome="failed",
                reason="audit_write_failed",
                fields={
                    "integration_id": str(integration.id),
                    "tool": _safe_log_text(tool.name),
                },
            )
