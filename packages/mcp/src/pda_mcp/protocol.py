"""Pure MCP 2026-07-28 protocol helpers shared by clients and servers.

This module intentionally depends only on the standard library so transports,
STDIO framing, managers and bundled servers can all share the same protocol
contract without import cycles.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, NoReturn

MAX_MCP_RESPONSE_BYTES = 1_048_576
MAX_STDIO_REQUEST_BYTES = 1_048_576
MAX_CONTENT_BLOCKS = 16
MAX_CONTENT_BYTES = 16_384
MAX_TOOLS_LIST_PAGES = 100
MAX_TOOLS_COUNT = 1_000
MAX_PROMPTS_LIST_PAGES = 100
MAX_PROMPTS_COUNT = 200
MAX_RESOURCES_COUNT = 500
MAX_RESOURCE_TEMPLATES_COUNT = 200
MAX_PROMPT_MESSAGES = 16
MAX_RESOURCE_CONTENTS = 16
MAX_PROMPT_DESCRIPTION_CHARS = 2048
MAX_PRIMITIVE_RESULT_BYTES = 12_000
MAX_RESOURCE_URI_CHARS = 2048

PROTOCOL_VERSION_LATEST = "2026-07-28"
PROTOCOL_VERSION_LEGACY = "2025-06-18"
PROTOCOL_VERSION_LEGACY_ALT = "2025-11-25"
PROTOCOL_VERSION_DEPRECATED_SSE = "2024-11-05"

SUPPORTED_LATEST_VERSIONS = (PROTOCOL_VERSION_LATEST,)
LEGACY_PROTOCOL_VERSIONS = frozenset(
    {PROTOCOL_VERSION_LEGACY, PROTOCOL_VERSION_LEGACY_ALT}
)
SERVER_SUPPORTED_VERSIONS = (PROTOCOL_VERSION_LATEST, PROTOCOL_VERSION_LEGACY)

META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"
PDA_META_PREFIX = "app.pda/"
PDA_META_TOOL_EFFECT = "app.pda/toolEffect"

CLIENT_INFO: dict[str, str] = {"name": "pda", "version": "1.0.0"}
CLIENT_CAPABILITIES: dict[str, object] = {}

JSONRPC_VERSION = "2.0"
JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603
MCP_HEADER_MISMATCH = -32020
MCP_MISSING_REQUIRED_CLIENT_CAPABILITY = -32021
MCP_UNSUPPORTED_PROTOCOL_VERSION = -32022
RECOGNIZED_LATEST_ERRORS = frozenset(
    {
        MCP_HEADER_MISMATCH,
        MCP_MISSING_REQUIRED_CLIENT_CAPABILITY,
        MCP_UNSUPPORTED_PROTOCOL_VERSION,
    }
)
LEGACY_RESOURCE_NOT_FOUND = -32002

MCP_PROTOCOL_VERSION_HEADER = "MCP-Protocol-Version"
MCP_METHOD_HEADER = "Mcp-Method"
MCP_NAME_HEADER = "Mcp-Name"
MCP_PARAM_PREFIX = "Mcp-Param-"
MCP_SESSION_ID_HEADER = "Mcp-Session-Id"

MRTR_ALLOWED_METHODS = frozenset({"tools/call", "prompts/get", "resources/read"})

_MAX_SAFE_INTEGER = 2**53 - 1
_HEADER_BASE64_PREFIX = "=?base64?"
_HEADER_BASE64_SUFFIX = "?="
_TCHAR_PATTERN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_DISALLOWED_HEADER_KEYWORDS = frozenset(
    {
        "items",
        "anyOf",
        "oneOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
        "additionalProperties",
        "$defs",
        "definitions",
    }
)


class TransportUnavailable(RuntimeError):
    """The MCP server could not be reached or returned an error."""

    def __init__(
        self,
        code: str = "transport_unavailable",
        *,
        http_status: int | None = None,
        jsonrpc_code: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.http_status = http_status
        self.jsonrpc_code = jsonrpc_code


class TransportTimeout(TransportUnavailable):
    """The MCP call exceeded its timeout."""

    def __init__(
        self,
        code: str = "transport_timeout",
        *,
        http_status: int | None = None,
        jsonrpc_code: int | None = None,
    ) -> None:
        super().__init__(
            code, http_status=http_status, jsonrpc_code=jsonrpc_code
        )


def jsonrpc_error_code_to_transport_code(code: int) -> str:
    """Map a JSON-RPC error code to a bounded, log-safe transport code."""
    match code:
        case -32020:
            return "header_mismatch"
        case -32021:
            return "missing_client_capability"
        case -32022:
            return "unsupported_protocol_version"
        case -32601:
            return "method_not_found"
        case -32602:
            return "invalid_params"
        case -32603:
            return "server_error"
        case _:
            return "jsonrpc_error"


class ServerProtocolError(Exception):
    """A request-level protocol failure that maps to an HTTP/JSON-RPC error."""

    def __init__(
        self,
        code: int,
        *,
        http_status: int = 400,
        message: str = "invalid_request",
        data: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.message = message
        self.data = data


def _reject_json_constant(value: str) -> NoReturn:
    del value
    raise ValueError("invalid_json_constant")


def strict_json_loads(data: bytes | str) -> object:
    """Parse JSON while rejecting NaN/Infinity constants."""
    return json.loads(data, parse_constant=_reject_json_constant)


def _valid_request_id(request_id: object) -> int | str:
    if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
        raise TypeError("invalid_request_id")
    return request_id


def _valid_method(method: object) -> str:
    if not isinstance(method, str) or not method:
        raise ValueError("invalid_method")
    return method


def _copy_params(
    params: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if params is None:
        return None
    if not isinstance(params, Mapping):
        raise TypeError("invalid_params")
    return dict(params)


def request_envelope(
    request_id: int | str,
    method: str,
    params: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build a JSON-RPC 2.0 request envelope."""
    envelope: dict[str, object] = {
        "jsonrpc": JSONRPC_VERSION,
        "id": _valid_request_id(request_id),
        "method": _valid_method(method),
    }
    copied = _copy_params(params)
    if copied is not None:
        envelope["params"] = copied
    return envelope


def notification_envelope(
    method: str,
    params: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build a JSON-RPC 2.0 notification envelope (no ``id``)."""
    envelope: dict[str, object] = {
        "jsonrpc": JSONRPC_VERSION,
        "method": _valid_method(method),
    }
    copied = _copy_params(params)
    if copied is not None:
        envelope["params"] = copied
    return envelope


def result_envelope(
    request_id: int | str,
    result: Mapping[str, object],
) -> dict[str, object]:
    """Build a JSON-RPC 2.0 success response envelope."""
    if not isinstance(result, Mapping):
        raise TypeError("invalid_result")
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": _valid_request_id(request_id),
        "result": dict(result),
    }


def error_envelope(
    request_id: int | str | None,
    code: int,
    message: str,
    data: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build a JSON-RPC 2.0 error response envelope."""
    if request_id is not None:
        _valid_request_id(request_id)
    if isinstance(code, bool) or not isinstance(code, int):
        raise TypeError("invalid_error_code")
    if not isinstance(message, str):
        raise TypeError("invalid_error_message")
    error: dict[str, object] = {"code": code, "message": message}
    if data is not None:
        if not isinstance(data, Mapping):
            raise TypeError("invalid_error_data")
        error["data"] = dict(data)
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "error": error}


def latest_meta(
    protocol_version: str = PROTOCOL_VERSION_LATEST,
) -> dict[str, object]:
    """Build the per-request ``_meta`` object for a 2026-07-28 request."""
    return {
        META_PROTOCOL_VERSION: protocol_version,
        META_CLIENT_CAPABILITIES: dict(CLIENT_CAPABILITIES),
        META_CLIENT_INFO: dict(CLIENT_INFO),
    }


def legacy_initialize_params(
    protocol_version: str = PROTOCOL_VERSION_LEGACY,
) -> dict[str, object]:
    """Build the legacy ``initialize`` handshake parameters."""
    return {
        "protocolVersion": protocol_version,
        "capabilities": dict(CLIENT_CAPABILITIES),
        "clientInfo": dict(CLIENT_INFO),
    }


@dataclass(frozen=True)
class ParsedJsonRpcMessage:
    request_id: int | str | None
    method: str
    params: Mapping[str, object]
    is_notification: bool


def _invalid_request() -> ServerProtocolError:
    return ServerProtocolError(
        JSONRPC_INVALID_REQUEST, http_status=400, message="invalid_request"
    )


def parse_jsonrpc_message(raw: object) -> ParsedJsonRpcMessage:
    """Validate an incoming JSON-RPC request or notification."""
    if not isinstance(raw, dict):
        raise _invalid_request()
    if raw.get("jsonrpc") != JSONRPC_VERSION:
        raise _invalid_request()
    method = raw.get("method")
    if not isinstance(method, str) or not method:
        raise _invalid_request()

    params_raw = raw.get("params", {})
    if not isinstance(params_raw, dict):
        raise _invalid_request()

    if "id" not in raw:
        return ParsedJsonRpcMessage(
            request_id=None,
            method=method,
            params=dict(params_raw),
            is_notification=True,
        )

    request_id = raw["id"]
    if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
        raise _invalid_request()
    return ParsedJsonRpcMessage(
        request_id=request_id,
        method=method,
        params=dict(params_raw),
        is_notification=False,
    )


@dataclass(frozen=True)
class JsonRpcFailure:
    code: int
    data: object | None
    http_status: int | None = None


@dataclass(frozen=True)
class JsonRpcResponse:
    request_id: int | str
    result: Mapping[str, object] | None
    failure: JsonRpcFailure | None


def _invalid_response(http_status: int | None) -> TransportUnavailable:
    return TransportUnavailable(
        "transport_invalid_response", http_status=http_status
    )


def parse_jsonrpc_response(
    raw: object,
    expected_id: int | str,
    *,
    http_status: int | None = None,
) -> JsonRpcResponse:
    """Validate a JSON-RPC response and drop untrusted error messages."""
    if not isinstance(raw, dict):
        raise _invalid_response(http_status)
    if raw.get("jsonrpc") != JSONRPC_VERSION:
        raise _invalid_response(http_status)
    if "id" not in raw:
        raise _invalid_response(http_status)
    response_id = raw["id"]
    if (
        isinstance(response_id, bool)
        or type(response_id) is not type(expected_id)
        or response_id != expected_id
    ):
        raise _invalid_response(http_status)

    has_result = "result" in raw
    has_error = "error" in raw
    if has_result == has_error:
        raise _invalid_response(http_status)

    if has_result:
        result = raw["result"]
        if not isinstance(result, dict):
            raise _invalid_response(http_status)
        return JsonRpcResponse(
            request_id=expected_id,
            result=dict(result),
            failure=None,
        )

    error = raw["error"]
    if not isinstance(error, dict):
        raise _invalid_response(http_status)
    code = error.get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        raise _invalid_response(http_status)
    return JsonRpcResponse(
        request_id=expected_id,
        result=None,
        failure=JsonRpcFailure(
            code=code,
            data=error.get("data"),
            http_status=http_status,
        ),
    )


def try_parse_jsonrpc_error_any_id(
    raw: object,
    *,
    http_status: int | None = None,
) -> JsonRpcFailure | None:
    """Extract a JSON-RPC error from an HTTP 4xx/5xx body if well formed."""
    if not isinstance(raw, dict):
        return None
    if raw.get("jsonrpc") != JSONRPC_VERSION:
        return None
    if "result" in raw:
        return None
    error = raw.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        return None
    if "id" in raw:
        response_id = raw["id"]
        if response_id is not None and (
            isinstance(response_id, bool)
            or not isinstance(response_id, (int, str))
        ):
            return None
    return JsonRpcFailure(
        code=code,
        data=error.get("data"),
        http_status=http_status,
    )


def validate_result_type(
    result: Mapping[str, object],
    *,
    method: str,
) -> Literal["complete", "input_required"]:
    """Validate ``resultType`` and reject MRTR results on unsupported methods."""
    if "resultType" not in result:
        return "complete"
    result_type = result["resultType"]
    if result_type == "complete":
        return "complete"
    if result_type == "input_required" and method in MRTR_ALLOWED_METHODS:
        return "input_required"
    raise TransportUnavailable("transport_invalid_response")


@dataclass(frozen=True)
class HeaderAnnotation:
    path: tuple[str, ...]
    header_name: str
    value_type: Literal["string", "integer", "boolean"]


class HeaderSchemaError(ValueError):
    """A tool schema has an invalid ``x-mcp-header`` declaration."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _contains_header_key(node: object) -> bool:
    if isinstance(node, Mapping):
        if "x-mcp-header" in node:
            return True
        return any(_contains_header_key(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(_contains_header_key(value) for value in node)
    return False


def extract_header_annotations(
    input_schema: Mapping[str, object] | None,
) -> tuple[HeaderAnnotation, ...]:
    """Extract statically reachable ``x-mcp-header`` parameter annotations."""
    if input_schema is None:
        return ()
    if not isinstance(input_schema, Mapping):
        raise HeaderSchemaError("invalid_header_location")

    annotations: list[HeaderAnnotation] = []
    seen_names: set[str] = set()

    def visit(
        node: object,
        path: tuple[str, ...],
        reachable: bool,
    ) -> None:
        if not isinstance(node, Mapping):
            return
        has_ref = "$ref" in node
        if "x-mcp-header" in node:
            if not reachable or has_ref or not path:
                raise HeaderSchemaError("invalid_header_location")
            raw_name = node["x-mcp-header"]
            if not isinstance(raw_name, str) or not _TCHAR_PATTERN.fullmatch(
                raw_name
            ):
                raise HeaderSchemaError("invalid_header_name")
            lowered = raw_name.lower()
            if lowered in seen_names:
                raise HeaderSchemaError("duplicate_header_name")
            header_type = node.get("type")
            value_type: Literal["string", "integer", "boolean"]
            if header_type == "string":
                value_type = "string"
            elif header_type == "integer":
                value_type = "integer"
            elif header_type == "boolean":
                value_type = "boolean"
            else:
                raise HeaderSchemaError("unsupported_header_type")
            seen_names.add(lowered)
            annotations.append(
                HeaderAnnotation(
                    path=path,
                    header_name=raw_name,
                    value_type=value_type,
                )
            )

        for key, value in node.items():
            if key == "properties":
                if not reachable or has_ref:
                    if _contains_header_key(value):
                        raise HeaderSchemaError("invalid_header_location")
                    continue
                if not isinstance(value, Mapping):
                    continue
                for property_name, property_schema in value.items():
                    if isinstance(property_name, str):
                        visit(
                            property_schema,
                            (*path, property_name),
                            True,
                        )
            elif key in _DISALLOWED_HEADER_KEYWORDS:
                if _contains_header_key(value):
                    raise HeaderSchemaError("invalid_header_location")
            elif key == "x-mcp-header":
                continue
            elif _contains_header_key(value):
                raise HeaderSchemaError("invalid_header_location")

    visit(input_schema, (), True)
    return tuple(annotations)


def _is_plain_header_string(value: str) -> bool:
    if not value:
        return False
    if value.startswith(_HEADER_BASE64_PREFIX) and value.endswith(
        _HEADER_BASE64_SUFFIX
    ):
        return False
    if value[0] in " \t" or value[-1] in " \t":
        return False
    return all(0x20 <= ord(char) <= 0x7E for char in value)


def encode_header_value(value: str | int | bool) -> str:
    """Encode a scalar for safe transport in an HTTP header."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        if not -_MAX_SAFE_INTEGER <= value <= _MAX_SAFE_INTEGER:
            raise ValueError("unsafe_integer")
        return str(value)
    if isinstance(value, str):
        if _is_plain_header_string(value):
            return value
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        return f"{_HEADER_BASE64_PREFIX}{encoded}{_HEADER_BASE64_SUFFIX}"
    raise ValueError("unsupported_header_value")


def decode_header_value(raw: str) -> str:
    """Decode an HTTP header value produced by ``encode_header_value``."""
    if raw.startswith(_HEADER_BASE64_PREFIX) and raw.endswith(
        _HEADER_BASE64_SUFFIX
    ):
        payload = raw[len(_HEADER_BASE64_PREFIX) : -len(_HEADER_BASE64_SUFFIX)]
        try:
            decoded = base64.b64decode(payload, validate=True)
            return decoded.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            raise ValueError("invalid_base64_header") from exc
    return raw


def encode_mcp_name(name: str) -> str:
    """Encode a non-empty MCP name for the ``Mcp-Name`` header."""
    if not isinstance(name, str) or not name:
        raise ValueError("invalid_mcp_name")
    return encode_header_value(name)


def decode_mcp_name(raw: str) -> str:
    """Decode a non-empty MCP name from the ``Mcp-Name`` header."""
    value = decode_header_value(raw)
    if not value:
        raise ValueError("invalid_mcp_name")
    return value


def _argument_value(
    arguments: Mapping[str, object],
    path: tuple[str, ...],
) -> tuple[bool, object]:
    current: object = arguments
    for segment in path:
        if not isinstance(current, Mapping) or segment not in current:
            return False, None
        current = current[segment]
        if current is None:
            return False, None
    return True, current


def mirror_param_headers(
    annotations: Sequence[HeaderAnnotation],
    arguments: Mapping[str, object],
) -> dict[str, str]:
    """Build ``Mcp-Param-*`` headers from arguments for annotated params."""
    headers: dict[str, str] = {}
    for annotation in annotations:
        found, value = _argument_value(arguments, annotation.path)
        if not found:
            continue
        if annotation.value_type == "boolean":
            if not isinstance(value, bool):
                raise TransportUnavailable("invalid_arguments")
            encoded = encode_header_value(value)
        elif annotation.value_type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise TransportUnavailable("invalid_arguments")
            encoded = encode_header_value(value)
        elif annotation.value_type == "string":
            if not isinstance(value, str):
                raise TransportUnavailable("invalid_arguments")
            encoded = encode_header_value(value)
        else:
            raise TransportUnavailable("invalid_arguments")
        headers[f"{MCP_PARAM_PREFIX}{annotation.header_name}"] = encoded
    return headers


def _header_mismatch() -> ServerProtocolError:
    return ServerProtocolError(
        MCP_HEADER_MISMATCH,
        http_status=400,
        message="header_mismatch",
    )


def validate_param_headers(
    annotations: Sequence[HeaderAnnotation],
    arguments: Mapping[str, object],
    headers: Mapping[str, str],
) -> None:
    """Verify ``Mcp-Param-*`` headers match the request body arguments."""
    lowered_headers = {key.lower(): value for key, value in headers.items()}
    for annotation in annotations:
        found, value = _argument_value(arguments, annotation.path)
        header_key = (
            f"{MCP_PARAM_PREFIX}{annotation.header_name}".lower()
        )
        if not found:
            if header_key in lowered_headers:
                raise _header_mismatch()
            continue
        if header_key not in lowered_headers:
            raise _header_mismatch()
        raw = lowered_headers[header_key]
        if not isinstance(raw, str):
            raise _header_mismatch()
        try:
            decoded = decode_header_value(raw)
        except ValueError:
            raise _header_mismatch() from None
        if isinstance(value, bool):
            canonical = "true" if value else "false"
        elif isinstance(value, int):
            canonical = str(value)
        elif isinstance(value, str):
            canonical = value
        else:
            raise _header_mismatch()
        if decoded != canonical:
            raise _header_mismatch()


@dataclass(frozen=True)
class SSEEvent:
    event: str | None
    data: str
    id: str | None


class SSEParser:
    """Incremental SSE parser with per-event and event-count bounds."""

    def __init__(
        self,
        max_event_bytes: int = MAX_MCP_RESPONSE_BYTES,
        max_events: int = 256,
    ) -> None:
        self._max_event_bytes = max_event_bytes
        self._max_events = max_events
        self._event: str | None = None
        self._data_lines: list[str] = []
        self._data_bytes = 0
        self._id: str | None = None
        self._event_count = 0

    @staticmethod
    def _strip_line_ending(line: str) -> str:
        if line.endswith("\r\n"):
            return line[:-2]
        if line.endswith(("\n", "\r")):
            return line[:-1]
        return line

    def _reset_event(self) -> None:
        self._event = None
        self._data_lines = []
        self._data_bytes = 0
        self._id = None

    def _dispatch(self) -> SSEEvent | None:
        if not self._data_lines:
            self._reset_event()
            return None
        if self._event_count >= self._max_events:
            raise TransportUnavailable("response_too_large")
        event = SSEEvent(
            event=self._event,
            data="\n".join(self._data_lines),
            id=self._id,
        )
        self._event_count += 1
        self._reset_event()
        return event

    def feed_line(self, line: str) -> SSEEvent | None:
        line = self._strip_line_ending(line)
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            return None
        if ":" in line:
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
        else:
            field = line
            value = ""
        if field == "event":
            self._event = value if value else None
        elif field == "data":
            added = len(value.encode("utf-8")) + (
                1 if self._data_lines else 0
            )
            if self._data_bytes + added > self._max_event_bytes:
                raise TransportUnavailable("response_too_large")
            self._data_bytes += added
            self._data_lines.append(value)
        elif field == "id":
            self._id = value if value else None
        return None

    def finish(self) -> SSEEvent | None:
        return self._dispatch()


@dataclass(frozen=True)
class MCPToolCallOutcome:
    content: tuple[dict[str, object], ...] = ()
    structured_content: object = None
    has_structured_content: bool = False
    is_error: bool = False


@dataclass(frozen=True)
class MCPToolErrorResult:
    content: tuple[dict[str, object], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "isError": True,
            "content": [dict(block) for block in self.content],
        }


class MCPInputRequired(RuntimeError):
    """MRTR result marker that retains only presence booleans."""

    def __init__(
        self,
        has_input_requests: bool = False,
        has_request_state: bool = False,
    ) -> None:
        super().__init__("input_required")
        self.has_input_requests = bool(has_input_requests)
        self.has_request_state = bool(has_request_state)


def _serialized_size(value: object) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise TransportUnavailable("transport_invalid_response") from exc


def _truncate_text_block(
    block: dict[str, object],
    budget: int,
) -> dict[str, object] | None:
    raw_text = block.get("text")
    if not isinstance(raw_text, str):
        return None
    candidate = dict(block)
    candidate["text"] = ""
    if _serialized_size(candidate) > budget:
        return None
    low = 0
    high = len(raw_text)
    best = 0
    while low <= high:
        middle = (low + high) // 2
        candidate["text"] = raw_text[:middle]
        if _serialized_size(candidate) <= budget:
            best = middle
            low = middle + 1
        else:
            high = middle - 1
    candidate["text"] = raw_text[:best]
    if _serialized_size(candidate) > budget:
        return None
    return candidate


def bound_content_blocks(blocks: object) -> tuple[dict[str, object], ...]:
    """Validate, cap and size-bound ``content`` blocks from a tool result."""
    if not isinstance(blocks, list):
        raise TransportUnavailable("transport_invalid_response")
    for item in blocks:
        if not isinstance(item, dict):
            raise TransportUnavailable("transport_invalid_response")

    bounded: list[dict[str, object]] = []
    budget = MAX_CONTENT_BYTES
    for item in blocks[:MAX_CONTENT_BLOCKS]:
        block = dict(item)
        size = _serialized_size(block)
        if size <= budget:
            bounded.append(block)
            budget -= size
            continue
        if block.get("type") == "text" and isinstance(
            block.get("text"), str
        ):
            truncated = _truncate_text_block(block, budget)
            if truncated is not None:
                truncated_size = _serialized_size(truncated)
                if truncated_size <= budget:
                    bounded.append(truncated)
                    budget -= truncated_size
    return tuple(bounded)


def parse_call_tool_result(
    result: Mapping[str, object],
) -> MCPToolCallOutcome:
    """Parse a ``tools/call`` result into a bounded internal outcome."""
    result_type = validate_result_type(result, method="tools/call")
    if result_type == "input_required":
        has_input_requests = (
            "inputRequests" in result
            and result["inputRequests"] is not None
        )
        has_request_state = (
            "requestState" in result and result["requestState"] is not None
        )
        if not has_input_requests and not has_request_state:
            raise TransportUnavailable("transport_invalid_response")
        raise MCPInputRequired(
            has_input_requests=has_input_requests,
            has_request_state=has_request_state,
        )

    raw_content = result.get("content")
    if not isinstance(raw_content, list):
        raise TransportUnavailable("transport_invalid_response")
    content = bound_content_blocks(raw_content)
    is_error = result.get("isError", False)
    if not isinstance(is_error, bool):
        raise TransportUnavailable("transport_invalid_response")
    has_structured_content = "structuredContent" in result
    structured_content = (
        result["structuredContent"] if has_structured_content else None
    )
    return MCPToolCallOutcome(
        content=content,
        structured_content=structured_content,
        has_structured_content=has_structured_content,
        is_error=is_error,
    )


def coerce_tool_outcome(raw: object) -> MCPToolCallOutcome:
    """Coerce transport-compatible tool results to ``MCPToolCallOutcome``."""
    if isinstance(raw, MCPToolCallOutcome):
        return raw
    if isinstance(raw, MCPToolErrorResult):
        return MCPToolCallOutcome(content=raw.content, is_error=True)
    if isinstance(raw, dict):
        return MCPToolCallOutcome(
            structured_content=raw,
            has_structured_content=True,
        )
    raise TransportUnavailable("transport_invalid_response")


@dataclass(frozen=True)
class MCPPromptResult:
    description: str | None
    messages: tuple[dict[str, object], ...]
    truncated: bool = False

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "messages": [dict(message) for message in self.messages],
            "truncated": self.truncated,
        }
        if self.description is not None:
            payload["description"] = self.description
        return payload


@dataclass(frozen=True)
class MCPResourceResult:
    contents: tuple[dict[str, object], ...]
    truncated: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "contents": [dict(item) for item in self.contents],
            "truncated": self.truncated,
        }


def _truncate_text_bytes(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    low = 0
    high = len(text)
    best = 0
    while low <= high:
        middle = (low + high) // 2
        if len(text[:middle].encode("utf-8")) <= max_bytes:
            best = middle
            low = middle + 1
        else:
            high = middle - 1
    return text[:best]


def _bounded_text(value: object, max_chars: int) -> str | None:
    if not isinstance(value, str):
        return None
    return value[:max_chars]


def _sanitize_prompt_content(content: object) -> dict[str, object]:
    if not isinstance(content, dict):
        raise TransportUnavailable("transport_invalid_response")
    kind = content.get("type")
    if kind == "text":
        text = content.get("text")
        if not isinstance(text, str):
            raise TransportUnavailable("transport_invalid_response")
        return {"type": "text", "text": text}
    if kind in {"image", "audio"}:
        result: dict[str, object] = {"type": kind, "omitted": True}
        mime = _bounded_text(content.get("mimeType"), 128)
        if mime:
            result["mime_type"] = mime
        return result
    if kind == "resource":
        resource = content.get("resource")
        if not isinstance(resource, dict):
            raise TransportUnavailable("transport_invalid_response")
        uri = resource.get("uri")
        if not isinstance(uri, str) or not uri:
            raise TransportUnavailable("transport_invalid_response")
        nested: dict[str, object] = {"uri": uri[:MAX_RESOURCE_URI_CHARS]}
        result: dict[str, object] = {"type": "resource", "resource": nested}
        mime = _bounded_text(resource.get("mimeType"), 128)
        if mime:
            nested["mime_type"] = mime
        text = resource.get("text")
        blob = resource.get("blob")
        if text is not None and not isinstance(text, str):
            raise TransportUnavailable("transport_invalid_response")
        if blob is not None and not isinstance(blob, str):
            raise TransportUnavailable("transport_invalid_response")
        if isinstance(text, str):
            nested["text"] = text
        elif isinstance(blob, str):
            nested["omitted"] = True
        else:
            raise TransportUnavailable("transport_invalid_response")
        return result
    if kind == "resource_link":
        uri = content.get("uri")
        if not isinstance(uri, str) or not uri:
            raise TransportUnavailable("transport_invalid_response")
        result = {"type": "resource_link", "uri": uri[:MAX_RESOURCE_URI_CHARS]}
        for key, target, limit in (
            ("name", "name", 256),
            ("title", "title", 256),
            ("description", "description", 2048),
            ("mimeType", "mime_type", 128),
        ):
            value = _bounded_text(content.get(key), limit)
            if value:
                result[target] = value
        return result
    raise TransportUnavailable("transport_invalid_response")


def _fit_prompt_result(
    description: str | None, messages: list[dict[str, object]]
) -> MCPPromptResult:
    def envelope(items: list[dict[str, object]], truncated: bool) -> dict[str, object]:
        payload: dict[str, object] = {"messages": items, "truncated": truncated}
        if description is not None:
            payload["description"] = description
        return payload

    kept: list[dict[str, object]] = []
    truncated = False
    for message in messages:
        candidate = envelope([*kept, message], True)
        if _serialized_size(candidate) <= MAX_PRIMITIVE_RESULT_BYTES:
            kept.append(message)
            continue
        content = message.get("content")
        if (
            isinstance(content, dict)
            and content.get("type") == "text"
            and isinstance(content.get("text"), str)
        ):
            overflow = _serialized_size(candidate) - MAX_PRIMITIVE_RESULT_BYTES
            allowed = len(content["text"].encode("utf-8")) - overflow - 16
            trimmed = dict(message)
            trimmed["content"] = {
                **content,
                "text": _truncate_text_bytes(content["text"], allowed),
            }
            if (
                _serialized_size(envelope([*kept, trimmed], True))
                <= MAX_PRIMITIVE_RESULT_BYTES
            ):
                kept.append(trimmed)
        truncated = True
        break
    if len(messages) > len(kept):
        truncated = True
    return MCPPromptResult(
        description=description,
        messages=tuple(kept),
        truncated=truncated,
    )


def parse_get_prompt_result(result: Mapping[str, object]) -> MCPPromptResult:
    """Parse a ``prompts/get`` result into a bounded prompt payload."""
    result_type = validate_result_type(result, method="prompts/get")
    if result_type == "input_required":
        has_input_requests = (
            "inputRequests" in result and result["inputRequests"] is not None
        )
        has_request_state = (
            "requestState" in result and result["requestState"] is not None
        )
        if not has_input_requests and not has_request_state:
            raise TransportUnavailable("transport_invalid_response")
        raise MCPInputRequired(
            has_input_requests=has_input_requests,
            has_request_state=has_request_state,
        )
    description = None
    if "description" in result:
        raw_description = result["description"]
        if raw_description is not None:
            if not isinstance(raw_description, str):
                raise TransportUnavailable("transport_invalid_response")
            description = raw_description[:MAX_PROMPT_DESCRIPTION_CHARS]
    raw_messages = result.get("messages")
    if not isinstance(raw_messages, list):
        raise TransportUnavailable("transport_invalid_response")
    messages: list[dict[str, object]] = []
    for item in raw_messages[:MAX_PROMPT_MESSAGES]:
        if not isinstance(item, dict):
            raise TransportUnavailable("transport_invalid_response")
        role = item.get("role")
        if role not in {"user", "assistant"}:
            raise TransportUnavailable("transport_invalid_response")
        content = _sanitize_prompt_content(item.get("content"))
        messages.append({"role": role, "content": content})
    truncated_messages = len(raw_messages) > MAX_PROMPT_MESSAGES
    fitted = _fit_prompt_result(description, messages)
    if truncated_messages and not fitted.truncated:
        return MCPPromptResult(
            description=fitted.description,
            messages=fitted.messages,
            truncated=True,
        )
    return fitted


def _fit_resource_contents(
    contents: list[dict[str, object]],
) -> MCPResourceResult:
    kept: list[dict[str, object]] = []
    truncated = False
    for item in contents:
        candidate = {"contents": [*kept, item], "truncated": True}
        if _serialized_size(candidate) <= MAX_PRIMITIVE_RESULT_BYTES:
            kept.append(item)
            continue
        text = item.get("text")
        if isinstance(text, str):
            overflow = _serialized_size(candidate) - MAX_PRIMITIVE_RESULT_BYTES
            allowed = len(text.encode("utf-8")) - overflow - 16
            trimmed = dict(item)
            trimmed["text"] = _truncate_text_bytes(text, allowed)
            if (
                _serialized_size({"contents": [*kept, trimmed], "truncated": True})
                <= MAX_PRIMITIVE_RESULT_BYTES
            ):
                kept.append(trimmed)
        truncated = True
        break
    if len(contents) > len(kept):
        truncated = True
    return MCPResourceResult(contents=tuple(kept), truncated=truncated)


def parse_read_resource_result(result: Mapping[str, object]) -> MCPResourceResult:
    """Parse a ``resources/read`` result into bounded resource contents."""
    result_type = validate_result_type(result, method="resources/read")
    if result_type == "input_required":
        has_input_requests = (
            "inputRequests" in result and result["inputRequests"] is not None
        )
        has_request_state = (
            "requestState" in result and result["requestState"] is not None
        )
        if not has_input_requests and not has_request_state:
            raise TransportUnavailable("transport_invalid_response")
        raise MCPInputRequired(
            has_input_requests=has_input_requests,
            has_request_state=has_request_state,
        )
    raw_contents = result.get("contents")
    if not isinstance(raw_contents, list):
        raise TransportUnavailable("transport_invalid_response")
    contents: list[dict[str, object]] = []
    for item in raw_contents[:MAX_RESOURCE_CONTENTS]:
        if not isinstance(item, dict):
            raise TransportUnavailable("transport_invalid_response")
        uri = item.get("uri")
        if not isinstance(uri, str) or not uri:
            raise TransportUnavailable("transport_invalid_response")
        mime = item.get("mimeType")
        if mime is not None and not isinstance(mime, str):
            raise TransportUnavailable("transport_invalid_response")
        text = item.get("text")
        blob = item.get("blob")
        if text is not None and not isinstance(text, str):
            raise TransportUnavailable("transport_invalid_response")
        if blob is not None and not isinstance(blob, str):
            raise TransportUnavailable("transport_invalid_response")
        if text is None and blob is None:
            raise TransportUnavailable("transport_invalid_response")
        entry: dict[str, object] = {"uri": uri[:MAX_RESOURCE_URI_CHARS]}
        if isinstance(mime, str) and mime:
            entry["mime_type"] = mime[:128]
        if isinstance(text, str):
            entry["text"] = text
        elif isinstance(blob, str):
            entry["omitted"] = True
        else:
            raise TransportUnavailable("transport_invalid_response")
        contents.append(entry)
    truncated_contents = len(raw_contents) > MAX_RESOURCE_CONTENTS
    fitted = _fit_resource_contents(contents)
    if truncated_contents and not fitted.truncated:
        return MCPResourceResult(contents=fitted.contents, truncated=True)
    return fitted


@dataclass(frozen=True)
class ServerProfile:
    name: str
    version: str = "0.1.0"
    supported_versions: tuple[str, ...] = SERVER_SUPPORTED_VERSIONS
    ttl_ms: int = 60_000
    cache_scope: Literal["public", "private"] = "private"


def server_capabilities(*, widgets: bool = True) -> dict[str, object]:
    capabilities: dict[str, object] = {"tools": {}}
    if widgets:
        capabilities["experimental"] = {"widgets": {}}
    return capabilities


def legacy_initialize_result(
    profile: ServerProfile,
    requested_version: str | None = None,
) -> dict[str, object]:
    version = (
        requested_version
        if requested_version in LEGACY_PROTOCOL_VERSIONS
        else PROTOCOL_VERSION_LEGACY
    )
    return {
        "protocolVersion": version,
        "capabilities": server_capabilities(),
        "serverInfo": {
            "name": profile.name,
            "version": profile.version,
        },
    }


def _server_meta(profile: ServerProfile) -> dict[str, object]:
    return {
        META_SERVER_INFO: {
            "name": profile.name,
            "version": profile.version,
        }
    }


def discover_result(profile: ServerProfile) -> dict[str, object]:
    return {
        "resultType": "complete",
        "supportedVersions": list(profile.supported_versions),
        "capabilities": server_capabilities(),
        "_meta": _server_meta(profile),
        "ttlMs": profile.ttl_ms,
        "cacheScope": profile.cache_scope,
    }


def tools_list_result(
    tools: Sequence[Mapping[str, object]],
    profile: ServerProfile,
) -> dict[str, object]:
    return {
        "resultType": "complete",
        "tools": [wire_tool_definition(tool) for tool in tools],
        "_meta": _server_meta(profile),
        "ttlMs": profile.ttl_ms,
        "cacheScope": profile.cache_scope,
    }


def widgets_list_result(
    widgets: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    return {
        "resultType": "complete",
        "widgets": [dict(widget) for widget in widgets],
    }


def call_tool_result(value: object) -> dict[str, object]:
    return {
        "resultType": "complete",
        "content": [
            {
                "type": "text",
                "text": json.dumps(value, ensure_ascii=False),
            }
        ],
        "structuredContent": value,
    }


def call_tool_error_result(code: str) -> dict[str, object]:
    error = MCPToolErrorResult(
        content=({"type": "text", "text": code},)
    ).as_dict()
    return {"resultType": "complete", **error}


def wire_tool_definition(tool: Mapping[str, object]) -> dict[str, object]:
    """Strip PDA-only tool fields and move the effect into ``_meta``."""
    wired = dict(tool)
    has_effect = "effect" in wired
    effect = wired.pop("effect", None)
    wired.pop("schema_hash", None)
    raw_meta = wired.get("_meta")
    if isinstance(raw_meta, Mapping):
        meta: dict[str, object] = dict(raw_meta)
        has_valid_meta = True
    else:
        meta = {}
        has_valid_meta = False
    if has_effect:
        meta[PDA_META_TOOL_EFFECT] = effect
        wired["_meta"] = meta
    elif has_valid_meta:
        wired["_meta"] = meta
    return wired


def classify_tool_failure(
    exc: BaseException,
) -> tuple[Literal["jsonrpc", "is_error", "internal"], str]:
    """Classify a server-side failure into JSON-RPC, isError or internal."""
    if isinstance(exc, ServerProtocolError):
        return ("jsonrpc", exc.message)
    if isinstance(exc, TransportUnavailable):
        code = exc.code or "transport_unavailable"
        if code in {"method_not_found", "not_initialized"}:
            return ("jsonrpc", code)
        return ("is_error", code)
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return ("is_error", "invalid_arguments")
    return ("internal", "internal_error")


def validate_http_origin(
    origin: str | None,
    allowed_origins: Collection[str],
) -> None:
    """Reject browser Origins outside the explicit allowlist (and ``null``)."""
    if origin is not None and (
        origin == "null" or origin not in allowed_origins
    ):
        raise ServerProtocolError(
            JSONRPC_INVALID_REQUEST,
            http_status=403,
            message="origin_not_allowed",
        )


def request_is_latest(
    request: ParsedJsonRpcMessage,
    headers: Mapping[str, str] | None = None,
) -> bool:
    """Return whether a request carries well-formed 2026-07-28 metadata."""
    meta = request.params.get("_meta")
    if not isinstance(meta, Mapping):
        return False
    version = meta.get(META_PROTOCOL_VERSION)
    capabilities = meta.get(META_CLIENT_CAPABILITIES)
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(capabilities, Mapping)
    ):
        return False
    if headers is not None:
        lowered = {key.lower(): value for key, value in headers.items()}
        if (
            lowered.get(MCP_PROTOCOL_VERSION_HEADER.lower()) != version
        ):
            return False
    return True


def validate_latest_request(
    request: ParsedJsonRpcMessage,
    *,
    headers: Mapping[str, str] | None = None,
    supported_versions: Sequence[str] = SERVER_SUPPORTED_VERSIONS,
) -> str:
    """Validate latest request ``_meta`` and HTTP headers; return the version."""
    meta = request.params.get("_meta")
    if not isinstance(meta, Mapping):
        raise ServerProtocolError(
            JSONRPC_INVALID_PARAMS,
            http_status=400,
            message="invalid_params",
        )
    version = meta.get(META_PROTOCOL_VERSION)
    capabilities = meta.get(META_CLIENT_CAPABILITIES)
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(capabilities, Mapping)
    ):
        raise ServerProtocolError(
            JSONRPC_INVALID_PARAMS,
            http_status=400,
            message="invalid_params",
        )

    if headers is not None:
        lowered = {key.lower(): value for key, value in headers.items()}
        if (
            lowered.get(MCP_PROTOCOL_VERSION_HEADER.lower()) != version
        ):
            raise _header_mismatch()
        if lowered.get(MCP_METHOD_HEADER.lower()) != request.method:
            raise _header_mismatch()
        if request.method in MRTR_ALLOWED_METHODS:
            raw_name = lowered.get(MCP_NAME_HEADER.lower())
            expected_key = (
                "uri" if request.method == "resources/read" else "name"
            )
            expected = request.params.get(expected_key)
            if raw_name is None or not isinstance(expected, str):
                raise _header_mismatch()
            try:
                decoded = decode_mcp_name(raw_name)
            except ValueError:
                raise _header_mismatch() from None
            if decoded != expected:
                raise _header_mismatch()

    if version not in supported_versions:
        raise ServerProtocolError(
            MCP_UNSUPPORTED_PROTOCOL_VERSION,
            http_status=400,
            message="unsupported_protocol_version",
            data={
                "supported": list(supported_versions),
                "requested": version,
            },
        )
    return version


class ResponseCache:
    """Bounded, thread-safe cache for cache-hinted MCP results."""

    def __init__(self, max_entries: int = 256) -> None:
        self._max_entries = max_entries
        self._entries: OrderedDict[object, tuple[float, object]] = (
            OrderedDict()
        )
        self._lock = threading.Lock()

    @staticmethod
    def key(
        *,
        endpoint: str,
        protocol_version: str,
        method: str,
        params: Mapping[str, object] | None = None,
        auth_context_key: str | None = None,
    ) -> tuple[object, ...]:
        canonical_params = json.dumps(
            params if params is not None else {},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
        return (
            endpoint,
            protocol_version,
            method,
            canonical_params,
            auth_context_key,
        )

    @staticmethod
    def parse_hints(
        result: Mapping[str, object],
    ) -> tuple[float, Literal["public", "private"]]:
        raw_ttl = result.get("ttlMs")
        if (
            isinstance(raw_ttl, bool)
            or not isinstance(raw_ttl, (int, float))
            or raw_ttl < 0
        ):
            ttl_ms = 0.0
        else:
            ttl_ms = float(raw_ttl)
        raw_scope = result.get("cacheScope")
        scope: Literal["public", "private"] = (
            "public" if raw_scope == "public" else "private"
        )
        return ttl_ms, scope

    def _purge_expired_locked(self, now: float) -> None:
        expired = [
            key
            for key, (expires_at, _) in self._entries.items()
            if now >= expires_at
        ]
        for key in expired:
            del self._entries[key]

    def get(self, key: object) -> object | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if time.monotonic() >= expires_at:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value

    def put(
        self,
        key: object,
        value: object,
        *,
        ttl_ms: float,
    ) -> None:
        if ttl_ms <= 0:
            return
        with self._lock:
            now = time.monotonic()
            self._purge_expired_locked(now)
            if self._max_entries <= 0:
                return
            if key in self._entries:
                del self._entries[key]
            while len(self._entries) >= self._max_entries:
                self._entries.popitem(last=False)
            self._entries[key] = (now + ttl_ms / 1000.0, value)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
