"""Shared contracts for bundled MCP servers (ADR-025, ADR-044)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from pda_mcp.model import canonical_hash
from pda_mcp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    MCP_METHOD_HEADER,
    MCP_NAME_HEADER,
    MCP_PROTOCOL_VERSION_HEADER,
    PROTOCOL_VERSION_LATEST,
    SERVER_SUPPORTED_VERSIONS,
    HeaderSchemaError,
    ParsedJsonRpcMessage,
    ServerProfile,
    ServerProtocolError,
    call_tool_error_result,
    call_tool_result,
    classify_tool_failure,
    discover_result,
    extract_header_annotations,
    legacy_initialize_result,
    parse_jsonrpc_message,
    request_is_latest,
    tools_list_result,
    validate_latest_request,
    validate_param_headers,
    widgets_list_result,
)
from pda_mcp.protocol import TransportUnavailable as ProtocolTransportUnavailable
from pda_mcp.transports import TransportUnavailable
from pda_security.tools import Effect


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class BundledServer(Protocol):
    """One bundled MCP server: read-only discovery plus one tool dispatcher."""

    @property
    def name(self) -> str: ...

    def list_tools(self) -> list[dict[str, object]]: ...

    def list_widgets(self) -> list[dict[str, object]]: ...

    def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]: ...


def build_tool_spec(
    *,
    name: str,
    description: str,
    effect: Effect,
    input_model: type[BaseModel],
    output_model: type[BaseModel],
) -> dict[str, object]:
    input_schema = input_model.model_json_schema()
    output_schema = output_model.model_json_schema()
    return {
        "name": name,
        "description": description,
        "inputSchema": input_schema,
        "outputSchema": output_schema,
        "effect": effect.value,
        "schema_hash": canonical_hash({"input": input_schema, "output": output_schema}),
    }


def validate_arguments[T: BaseModel](model: type[T], arguments: Mapping[str, Any]) -> T:
    if not isinstance(arguments, Mapping):
        raise TransportUnavailable("invalid_arguments")
    try:
        return model.model_validate(dict(arguments))
    except ValidationError:
        raise TransportUnavailable("invalid_arguments") from None


def _server_profile(server: BundledServer) -> ServerProfile:
    return ServerProfile(
        name=server.name,
        version="0.1.0",
        supported_versions=SERVER_SUPPORTED_VERSIONS,
        ttl_ms=60_000,
        cache_scope="private",
    )


def _coerce_request(
    request: ParsedJsonRpcMessage | Mapping[str, Any],
) -> ParsedJsonRpcMessage:
    if isinstance(request, ParsedJsonRpcMessage):
        return request
    if not isinstance(request, Mapping):
        raise ServerProtocolError(
            JSONRPC_INVALID_REQUEST, http_status=400, message="invalid_request"
        )
    if "jsonrpc" in request:
        return parse_jsonrpc_message(dict(request))
    method = request.get("method")
    if not isinstance(method, str) or not method:
        raise ServerProtocolError(
            JSONRPC_INVALID_REQUEST, http_status=400, message="invalid_request"
        )
    params = request.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, Mapping):
        raise ServerProtocolError(
            JSONRPC_INVALID_REQUEST, http_status=400, message="invalid_request"
        )
    request_id = request.get("id")
    if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
        request_id = None
    return ParsedJsonRpcMessage(
        request_id=request_id,
        method=method,
        params=dict(params),
        is_notification="id" not in request,
    )


def _headers_indicate_latest(headers: Mapping[str, str] | None) -> bool:
    if headers is None:
        return False
    lowered = {key.lower(): value for key, value in headers.items()}
    if MCP_METHOD_HEADER.lower() in lowered or MCP_NAME_HEADER.lower() in lowered:
        return True
    return (
        lowered.get(MCP_PROTOCOL_VERSION_HEADER.lower())
        == PROTOCOL_VERSION_LATEST
    )


def is_latest_candidate(
    request: ParsedJsonRpcMessage,
    headers: Mapping[str, str] | None = None,
) -> bool:
    """Return whether a request claims 2026-07-28 semantics."""
    if request.method == "server/discover":
        return True
    if "_meta" in request.params:
        return True
    return request_is_latest(request, headers) or _headers_indicate_latest(headers)


def _normalized_tool_exception(exc: BaseException) -> BaseException:
    if isinstance(exc, ProtocolTransportUnavailable):
        return exc
    if isinstance(exc, TransportUnavailable):
        code = getattr(exc, "code", None)
        if not isinstance(code, str) or not code:
            code = str(exc) or "transport_unavailable"
        return ProtocolTransportUnavailable(code)
    return exc


def _call_tool(
    server: BundledServer,
    request: ParsedJsonRpcMessage,
    *,
    headers: Mapping[str, str] | None,
    latest: bool,
) -> dict[str, object]:
    params = request.params
    name = params.get("name")
    arguments = params.get("arguments", {})
    if not isinstance(name, str) or not name:
        raise ServerProtocolError(
            JSONRPC_INVALID_PARAMS, http_status=400, message="invalid_params"
        )
    if not isinstance(arguments, Mapping):
        raise ServerProtocolError(
            JSONRPC_INVALID_PARAMS, http_status=400, message="invalid_params"
        )
    arguments_dict = dict(arguments)
    tool = next(
        (
            item
            for item in server.list_tools()
            if item.get("name") == name
        ),
        None,
    )
    if tool is None:
        raise ServerProtocolError(
            JSONRPC_INVALID_PARAMS, http_status=400, message="unknown_tool"
        )
    if latest and headers is not None:
        raw_schema = tool.get("inputSchema")
        schema = raw_schema if isinstance(raw_schema, Mapping) else None
        try:
            annotations = extract_header_annotations(schema)
        except HeaderSchemaError:
            raise ServerProtocolError(
                JSONRPC_INTERNAL_ERROR,
                http_status=500,
                message="internal_error",
            ) from None
        validate_param_headers(annotations, arguments_dict, headers)
    try:
        value = server.call_tool(name, arguments_dict)
    except Exception as exc:  # noqa: BLE001 - classified into safe tool errors
        outcome, code = classify_tool_failure(_normalized_tool_exception(exc))
        if outcome == "is_error":
            return call_tool_error_result(code)
        if outcome == "jsonrpc":
            raise ServerProtocolError(
                JSONRPC_INVALID_PARAMS, http_status=400, message=code
            ) from None
        raise ServerProtocolError(
            JSONRPC_INTERNAL_ERROR,
            http_status=500,
            message="internal_error",
        ) from None
    return call_tool_result(value)


def dispatch(
    server: BundledServer,
    request: ParsedJsonRpcMessage | Mapping[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
    profile: ServerProfile | None = None,
) -> dict[str, object]:
    """Dispatch one MCP method using the shared 2026-07-28 server contract."""
    parsed = _coerce_request(request)
    active_profile = profile or _server_profile(server)
    method = parsed.method

    if method == "initialize":
        requested_version = parsed.params.get("protocolVersion")
        return legacy_initialize_result(
            active_profile,
            requested_version=(
                requested_version if isinstance(requested_version, str) else None
            ),
        )

    latest = is_latest_candidate(parsed, headers)
    if latest:
        validate_latest_request(
            parsed,
            headers=headers,
            supported_versions=active_profile.supported_versions,
        )

    if method == "server/discover":
        return discover_result(active_profile)
    if method == "ping":
        return {"resultType": "complete"} if latest else {}
    if method == "tools/list":
        if "cursor" in parsed.params:
            raise ServerProtocolError(
                JSONRPC_INVALID_PARAMS,
                http_status=400,
                message="invalid_cursor",
            )
        return tools_list_result(server.list_tools(), active_profile)
    if method == "widgets/list":
        return widgets_list_result(server.list_widgets())
    if method == "tools/call":
        return _call_tool(server, parsed, headers=headers, latest=latest)
    raise ServerProtocolError(
        JSONRPC_METHOD_NOT_FOUND, http_status=404, message="method_not_found"
    )


def _transport_error(exc: ServerProtocolError) -> TransportUnavailable:
    factory: Any = TransportUnavailable
    try:
        return factory(
            exc.message,
            http_status=exc.http_status,
            jsonrpc_code=exc.code,
        )
    except TypeError:
        return TransportUnavailable(exc.message)


class MemoryBundledClient:
    """In-memory MCP client for bundled servers; never performs I/O."""

    def __init__(self, server: BundledServer) -> None:
        self.server = server

    async def list_tools(self) -> list[dict[str, object]]:
        return self.server.list_tools()

    async def list_widgets(self) -> list[dict[str, object]]:
        return self.server.list_widgets()

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        try:
            return self.server.call_tool(name, arguments)
        except TransportUnavailable:
            raise
        except (ValueError, KeyError, TypeError) as exc:
            raise TransportUnavailable("invalid_arguments") from exc

    async def request(
        self, method: str, params: Mapping[str, Any] | None = None
    ) -> dict[str, object]:
        request: dict[str, Any] = {"method": method}
        if params is not None:
            request["params"] = dict(params)
        try:
            return dispatch(self.server, request)
        except ServerProtocolError as exc:
            raise _transport_error(exc) from exc


__all__ = [
    "BundledServer",
    "MemoryBundledClient",
    "StrictModel",
    "build_tool_spec",
    "dispatch",
    "is_latest_candidate",
    "validate_arguments",
]
