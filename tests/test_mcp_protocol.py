"""Unit tests for the pure MCP 2026-07-28 protocol helpers (FR-11, ADR-044)."""

from __future__ import annotations

import base64
import json
import threading
import time

import pytest

from pda_mcp.protocol import (
    CLIENT_CAPABILITIES,
    CLIENT_INFO,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    LEGACY_PROTOCOL_VERSIONS,
    MAX_CONTENT_BLOCKS,
    MAX_CONTENT_BYTES,
    MAX_MCP_RESPONSE_BYTES,
    MAX_PRIMITIVE_RESULT_BYTES,
    MCP_HEADER_MISMATCH,
    MCP_METHOD_HEADER,
    MCP_MISSING_REQUIRED_CLIENT_CAPABILITY,
    MCP_NAME_HEADER,
    MCP_PARAM_PREFIX,
    MCP_PROTOCOL_VERSION_HEADER,
    MCP_UNSUPPORTED_PROTOCOL_VERSION,
    META_CLIENT_CAPABILITIES,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    MRTR_ALLOWED_METHODS,
    PDA_META_TOOL_EFFECT,
    PROTOCOL_VERSION_LATEST,
    PROTOCOL_VERSION_LEGACY,
    PROTOCOL_VERSION_LEGACY_ALT,
    RECOGNIZED_LATEST_ERRORS,
    SERVER_SUPPORTED_VERSIONS,
    HeaderAnnotation,
    HeaderSchemaError,
    JsonRpcFailure,
    MCPInputRequired,
    MCPPromptResult,
    MCPResourceResult,
    MCPToolCallOutcome,
    MCPToolErrorResult,
    ParsedJsonRpcMessage,
    ResponseCache,
    ServerProfile,
    ServerProtocolError,
    SSEEvent,
    SSEParser,
    TransportTimeout,
    TransportUnavailable,
    bound_content_blocks,
    call_tool_error_result,
    call_tool_result,
    classify_tool_failure,
    coerce_tool_outcome,
    decode_header_value,
    decode_mcp_name,
    discover_result,
    encode_header_value,
    encode_mcp_name,
    error_envelope,
    extract_header_annotations,
    jsonrpc_error_code_to_transport_code,
    latest_meta,
    legacy_initialize_params,
    legacy_initialize_result,
    mirror_param_headers,
    notification_envelope,
    parse_call_tool_result,
    parse_get_prompt_result,
    parse_jsonrpc_message,
    parse_jsonrpc_response,
    parse_read_resource_result,
    request_envelope,
    request_is_latest,
    result_envelope,
    server_capabilities,
    strict_json_loads,
    tools_list_result,
    try_parse_jsonrpc_error_any_id,
    validate_http_origin,
    validate_latest_request,
    validate_param_headers,
    validate_result_type,
    widgets_list_result,
    wire_tool_definition,
)


def _latest_request(
    method: str = "server/discover",
    *,
    params: dict[str, object] | None = None,
    version: str = PROTOCOL_VERSION_LATEST,
    request_id: int | str = 1,
) -> ParsedJsonRpcMessage:
    body = dict(params or {})
    body["_meta"] = {
        META_PROTOCOL_VERSION: version,
        META_CLIENT_CAPABILITIES: {},
    }
    return parse_jsonrpc_message(request_envelope(request_id, method, body))


def test_constants_match_specification() -> None:
    assert MAX_MCP_RESPONSE_BYTES == 1_048_576
    assert MAX_CONTENT_BLOCKS == 16
    assert MAX_CONTENT_BYTES == 16_384
    assert PROTOCOL_VERSION_LATEST == "2026-07-28"
    assert PROTOCOL_VERSION_LEGACY == "2025-06-18"
    assert PROTOCOL_VERSION_LEGACY_ALT == "2025-11-25"
    assert SERVER_SUPPORTED_VERSIONS == (
        PROTOCOL_VERSION_LATEST,
        PROTOCOL_VERSION_LEGACY,
    )
    assert LEGACY_PROTOCOL_VERSIONS == frozenset(
        {PROTOCOL_VERSION_LEGACY, PROTOCOL_VERSION_LEGACY_ALT}
    )
    assert RECOGNIZED_LATEST_ERRORS == frozenset(
        {
            MCP_HEADER_MISMATCH,
            MCP_MISSING_REQUIRED_CLIENT_CAPABILITY,
            MCP_UNSUPPORTED_PROTOCOL_VERSION,
        }
    )
    assert MRTR_ALLOWED_METHODS == frozenset(
        {"tools/call", "prompts/get", "resources/read"}
    )
    assert MCP_HEADER_MISMATCH == -32020
    assert MCP_MISSING_REQUIRED_CLIENT_CAPABILITY == -32021
    assert MCP_UNSUPPORTED_PROTOCOL_VERSION == -32022
    assert JSONRPC_PARSE_ERROR == -32700
    assert JSONRPC_INVALID_REQUEST == -32600
    assert JSONRPC_METHOD_NOT_FOUND == -32601
    assert JSONRPC_INVALID_PARAMS == -32602
    assert MCP_PROTOCOL_VERSION_HEADER == "MCP-Protocol-Version"
    assert MCP_METHOD_HEADER == "Mcp-Method"
    assert MCP_NAME_HEADER == "Mcp-Name"
    assert MCP_PARAM_PREFIX == "Mcp-Param-"
    assert META_PROTOCOL_VERSION == "io.modelcontextprotocol/protocolVersion"
    assert META_CLIENT_CAPABILITIES == "io.modelcontextprotocol/clientCapabilities"
    assert META_SERVER_INFO == "io.modelcontextprotocol/serverInfo"
    assert PDA_META_TOOL_EFFECT == "app.pda/toolEffect"
    assert CLIENT_INFO == {"name": "pda", "version": "1.0.0"}
    assert CLIENT_CAPABILITIES == {}


def test_transport_exception_attributes_and_code_mapping() -> None:
    exc = TransportUnavailable("bad", http_status=400, jsonrpc_code=-32600)
    assert isinstance(exc, RuntimeError)
    assert exc.code == "bad"
    assert exc.http_status == 400
    assert exc.jsonrpc_code == -32600
    assert str(exc) == "bad"

    timeout = TransportTimeout()
    assert isinstance(timeout, TransportUnavailable)
    assert timeout.code == "transport_timeout"

    assert jsonrpc_error_code_to_transport_code(-32020) == "header_mismatch"
    assert jsonrpc_error_code_to_transport_code(-32021) == "missing_client_capability"
    assert (
        jsonrpc_error_code_to_transport_code(-32022) == "unsupported_protocol_version"
    )
    assert jsonrpc_error_code_to_transport_code(-32601) == "method_not_found"
    assert jsonrpc_error_code_to_transport_code(-32602) == "invalid_params"
    assert jsonrpc_error_code_to_transport_code(-32603) == "server_error"
    assert jsonrpc_error_code_to_transport_code(-32002) == "jsonrpc_error"


def test_server_protocol_error_fields() -> None:
    exc = ServerProtocolError(
        MCP_HEADER_MISMATCH,
        http_status=400,
        message="header_mismatch",
        data={"a": 1},
    )
    assert exc.code == MCP_HEADER_MISMATCH
    assert exc.http_status == 400
    assert exc.message == "header_mismatch"
    assert exc.data == {"a": 1}


def test_strict_json_loads_rejects_non_finite_constants() -> None:
    assert strict_json_loads(b'{"a": 1}') == {"a": 1}
    assert strict_json_loads('{"a": "NaN"}') == {"a": "NaN"}
    for raw in ("NaN", "Infinity", "-Infinity", '{"a": NaN}'):
        with pytest.raises(ValueError):
            strict_json_loads(raw)


def test_envelopes_and_metadata_helpers() -> None:
    request = request_envelope(1, "tools/list", {"cursor": ""})
    assert request == {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {"cursor": ""},
    }
    assert request_envelope("abc", "ping") == {
        "jsonrpc": "2.0",
        "id": "abc",
        "method": "ping",
    }
    for bad_id in (True, None, 1.5, [], {}):
        with pytest.raises(TypeError):
            request_envelope(bad_id, "ping")  # type: ignore[arg-type]

    assert notification_envelope("notifications/initialized") == {
        "jsonrpc": "2.0",
        "method": "notifications/initialized",
    }
    assert result_envelope(7, {"ok": True}) == {
        "jsonrpc": "2.0",
        "id": 7,
        "result": {"ok": True},
    }
    assert error_envelope(None, -32601, "not found") == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32601, "message": "not found"},
    }
    assert error_envelope(1, -32602, "bad", {"detail": 1})["error"] == {
        "code": -32602,
        "message": "bad",
        "data": {"detail": 1},
    }

    meta = latest_meta()
    assert meta == {
        META_PROTOCOL_VERSION: PROTOCOL_VERSION_LATEST,
        META_CLIENT_CAPABILITIES: {},
        META_CLIENT_INFO: {"name": "pda", "version": "1.0.0"},
    }
    meta[META_CLIENT_INFO]["name"] = "mutated"  # type: ignore[index]
    assert CLIENT_INFO["name"] == "pda"

    legacy = legacy_initialize_params(PROTOCOL_VERSION_LEGACY_ALT)
    assert legacy == {
        "protocolVersion": PROTOCOL_VERSION_LEGACY_ALT,
        "capabilities": {},
        "clientInfo": {"name": "pda", "version": "1.0.0"},
    }
    legacy["clientInfo"]["name"] = "mutated"  # type: ignore[index]
    assert CLIENT_INFO["name"] == "pda"


def test_parse_jsonrpc_message_request_notification_and_errors() -> None:
    parsed = parse_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": "r-1",
            "method": "tools/call",
            "params": {"name": "x"},
        }
    )
    assert parsed == ParsedJsonRpcMessage(
        request_id="r-1",
        method="tools/call",
        params={"name": "x"},
        is_notification=False,
    )

    notification = parse_jsonrpc_message(
        {"jsonrpc": "2.0", "method": "notifications/cancelled"}
    )
    assert notification.request_id is None
    assert notification.is_notification is True
    assert notification.params == {}

    invalid_messages: list[object] = [
        None,
        [],
        {},
        {"jsonrpc": "1.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1, "method": ""},
        {"jsonrpc": "2.0", "id": 1, "method": 3},
        {"jsonrpc": "2.0", "id": None, "method": "ping"},
        {"jsonrpc": "2.0", "id": True, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1.5, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []},
    ]
    for raw in invalid_messages:
        with pytest.raises(ServerProtocolError) as exc_info:
            parse_jsonrpc_message(raw)
        assert exc_info.value.code == JSONRPC_INVALID_REQUEST
        assert exc_info.value.http_status == 400
        assert exc_info.value.message == "invalid_request"


def test_parse_jsonrpc_response_result_error_and_strict_id() -> None:
    response = parse_jsonrpc_response(
        {"jsonrpc": "2.0", "id": 5, "result": {"ok": True}},
        5,
    )
    assert response.request_id == 5
    assert response.result == {"ok": True}
    assert response.failure is None

    failure = parse_jsonrpc_response(
        {
            "jsonrpc": "2.0",
            "id": "a",
            "error": {"code": -32601, "message": "secret text", "data": {"x": 1}},
        },
        "a",
        http_status=404,
    )
    assert failure.result is None
    assert failure.failure == JsonRpcFailure(
        code=-32601, data={"x": 1}, http_status=404
    )
    assert not hasattr(failure.failure, "message")

    malformed: list[object] = [
        None,
        {"jsonrpc": "1.0", "id": 5, "result": {}},
        {"jsonrpc": "2.0", "result": {}},
        {"jsonrpc": "2.0", "id": "5", "result": {}},
        {"jsonrpc": "2.0", "id": True, "result": {}},
        {"jsonrpc": "2.0", "id": 5},
        {"jsonrpc": "2.0", "id": 5, "result": {}, "error": {"code": 1}},
        {"jsonrpc": "2.0", "id": 5, "result": []},
        {"jsonrpc": "2.0", "id": 5, "error": {"code": "1"}},
        {"jsonrpc": "2.0", "id": 5, "error": {"code": True}},
        {"jsonrpc": "2.0", "id": 5, "error": []},
    ]
    for raw in malformed:
        with pytest.raises(TransportUnavailable) as exc_info:
            parse_jsonrpc_response(raw, 5, http_status=502)
        assert exc_info.value.code == "transport_invalid_response"
        assert exc_info.value.http_status == 502


def test_try_parse_jsonrpc_error_any_id() -> None:
    parsed = try_parse_jsonrpc_error_any_id(
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32601, "message": "x"}},
        http_status=404,
    )
    assert parsed == JsonRpcFailure(code=-32601, data=None, http_status=404)
    assert try_parse_jsonrpc_error_any_id(
        {"jsonrpc": "2.0", "id": "other", "error": {"code": -32022, "data": {}}}
    ) == JsonRpcFailure(code=-32022, data={}, http_status=None)
    for raw in (
        None,
        {"id": 1, "error": {"code": 1}},
        {"jsonrpc": "1.0", "id": 1, "error": {"code": 1}},
        {"jsonrpc": "2.0", "id": 1, "result": {}, "error": {"code": 1}},
        {"jsonrpc": "2.0", "id": 1, "error": {"code": True}},
        {"jsonrpc": "2.0", "id": 1, "error": {}},
        {"jsonrpc": "2.0", "id": True, "error": {"code": 1}},
    ):
        assert try_parse_jsonrpc_error_any_id(raw) is None


def test_validate_result_type() -> None:
    assert validate_result_type({}, method="tools/list") == "complete"
    assert validate_result_type({"resultType": "complete"}, method="tools/list") == "complete"
    for method in MRTR_ALLOWED_METHODS:
        assert (
            validate_result_type({"resultType": "input_required"}, method=method)
            == "input_required"
        )
    with pytest.raises(TransportUnavailable) as exc_info:
        validate_result_type({"resultType": "input_required"}, method="tools/list")
    assert exc_info.value.code == "transport_invalid_response"
    for bad in ("unknown", None, 1, []):
        with pytest.raises(TransportUnavailable):
            validate_result_type({"resultType": bad}, method="tools/call")


def test_extract_header_annotations_valid_and_nested() -> None:
    schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "x-mcp-header": "Query"},
            "limit": {"type": "integer", "x-mcp-header": "X-Limit"},
            "dry_run": {"type": "boolean", "x-mcp-header": "X-Dry-Run"},
            "nested": {
                "type": "object",
                "properties": {
                    "token": {"type": "string", "x-mcp-header": "X-Token"},
                },
            },
        },
    }
    annotations = extract_header_annotations(schema)
    assert annotations == (
        HeaderAnnotation(path=("query",), header_name="Query", value_type="string"),
        HeaderAnnotation(path=("limit",), header_name="X-Limit", value_type="integer"),
        HeaderAnnotation(
            path=("dry_run",), header_name="X-Dry-Run", value_type="boolean"
        ),
        HeaderAnnotation(
            path=("nested", "token"), header_name="X-Token", value_type="string"
        ),
    )
    assert extract_header_annotations(None) == ()
    assert extract_header_annotations({"type": "object"}) == ()


@pytest.mark.parametrize(
    "keyword,value",
    [
        ("items", {"type": "string", "x-mcp-header": "X-Item"}),
        ("anyOf", [{"type": "string", "x-mcp-header": "X-Any"}]),
        ("oneOf", [{"type": "string", "x-mcp-header": "X-One"}]),
        ("allOf", [{"type": "string", "x-mcp-header": "X-All"}]),
        ("not", {"type": "string", "x-mcp-header": "X-Not"}),
        ("if", {"type": "string", "x-mcp-header": "X-If"}),
        ("then", {"type": "string", "x-mcp-header": "X-Then"}),
        ("else", {"type": "string", "x-mcp-header": "X-Else"}),
        (
            "additionalProperties",
            {"type": "string", "x-mcp-header": "X-Additional"},
        ),
        ("$defs", {"foo": {"type": "string", "x-mcp-header": "X-Def"}}),
        ("definitions", {"foo": {"type": "string", "x-mcp-header": "X-Def2"}}),
    ],
)
def test_extract_header_annotations_rejects_disallowed_locations(
    keyword: str, value: object
) -> None:
    schema: dict[str, object] = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        keyword: value,
    }
    with pytest.raises(HeaderSchemaError) as exc_info:
        extract_header_annotations(schema)
    assert exc_info.value.reason == "invalid_header_location"


def test_extract_header_annotations_rejects_ref_root_and_nested_disallowed() -> None:
    with pytest.raises(HeaderSchemaError) as exc_info:
        extract_header_annotations(
            {
                "type": "object",
                "properties": {
                    "x": {
                        "$ref": "#/$defs/x",
                        "type": "string",
                        "x-mcp-header": "X-Ref",
                    }
                },
            }
        )
    assert exc_info.value.reason == "invalid_header_location"

    with pytest.raises(HeaderSchemaError) as exc_info:
        extract_header_annotations({"type": "string", "x-mcp-header": "X-Root"})
    assert exc_info.value.reason == "invalid_header_location"

    with pytest.raises(HeaderSchemaError) as exc_info:
        extract_header_annotations(
            {
                "type": "object",
                "properties": {
                    "arr": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "inner": {
                                    "type": "string",
                                    "x-mcp-header": "X-Inner",
                                }
                            },
                        },
                    }
                },
            }
        )
    assert exc_info.value.reason == "invalid_header_location"


def test_extract_header_annotations_name_type_and_duplicate_errors() -> None:
    for name in ("", "Bad Name", "Bad:Name", "X\nY", 1, None):
        with pytest.raises(HeaderSchemaError) as exc_info:
            extract_header_annotations(
                {
                    "type": "object",
                    "properties": {
                        "x": {"type": "string", "x-mcp-header": name},
                    },
                }
            )
        assert exc_info.value.reason == "invalid_header_name"

    with pytest.raises(HeaderSchemaError) as exc_info:
        extract_header_annotations(
            {
                "type": "object",
                "properties": {
                    "a": {"type": "string", "x-mcp-header": "X-Dup"},
                    "b": {"type": "integer", "x-mcp-header": "x-dup"},
                },
            }
        )
    assert exc_info.value.reason == "duplicate_header_name"

    for schema_type in ("number", "object", "array", None, ["string"]):
        prop: dict[str, object] = {"x-mcp-header": "X-Type"}
        if schema_type is not None:
            prop["type"] = schema_type
        with pytest.raises(HeaderSchemaError) as exc_info:
            extract_header_annotations(
                {"type": "object", "properties": {"x": prop}}
            )
        assert exc_info.value.reason == "unsupported_header_type"


def test_encode_decode_header_values() -> None:
    assert encode_header_value("plain") == "plain"
    assert encode_header_value("") == "=?base64??="
    assert decode_header_value("=?base64??=") == ""
    assert encode_header_value(" leading") != " leading"
    assert encode_header_value("trailing ") != "trailing "
    assert encode_header_value("tab\there") != "tab\there"
    assert encode_header_value("caf\u00e9") != "caf\u00e9"
    assert encode_header_value("=?base64?abc?=") != "=?base64?abc?="
    assert encode_header_value("=?base64?abc") == "=?base64?abc"
    assert encode_header_value(True) == "true"
    assert encode_header_value(False) == "false"
    assert encode_header_value(0) == "0"
    assert encode_header_value(-42) == "-42"
    assert encode_header_value(2**53 - 1) == str(2**53 - 1)
    assert encode_header_value(-(2**53 - 1)) == str(-(2**53 - 1))
    for unsafe in (2**53, -(2**53), 10**100):
        with pytest.raises(ValueError, match="unsafe_integer"):
            encode_header_value(unsafe)

    for value in ("caf\u00e9", " a ", "", "=?base64?abc?=", "line\nbreak", "x"):
        encoded = encode_header_value(value)
        assert decode_header_value(encoded) == value

    expected = "=?base64?" + base64.b64encode("caf\u00e9".encode()).decode() + "?="
    assert encode_header_value("caf\u00e9") == expected
    assert decode_header_value("plain") == "plain"
    for invalid in ("=?base64?***?=", "=?base64?abc?=", "=?base64?/w==?="):
        with pytest.raises(ValueError, match="invalid_base64_header"):
            decode_header_value(invalid)


def test_mcp_name_encoding_uses_header_rules() -> None:
    assert encode_mcp_name("my_tool") == "my_tool"
    assert decode_mcp_name("my_tool") == "my_tool"
    assert encode_mcp_name("tool name") == "tool name"
    assert encode_mcp_name("caf\u00e9") == (
        "=?base64?" + base64.b64encode("caf\u00e9".encode()).decode() + "?="
    )
    assert decode_mcp_name(encode_mcp_name("caf\u00e9")) == "caf\u00e9"
    with pytest.raises(ValueError):
        encode_mcp_name("")
    with pytest.raises(ValueError):
        decode_mcp_name("=?base64??=")


def test_mirror_and_validate_param_headers() -> None:
    annotations = (
        HeaderAnnotation(path=("query",), header_name="Query", value_type="string"),
        HeaderAnnotation(path=("limit",), header_name="X-Limit", value_type="integer"),
        HeaderAnnotation(path=("dry_run",), header_name="X-Dry-Run", value_type="boolean"),
        HeaderAnnotation(
            path=("nested", "token"), header_name="X-Token", value_type="string"
        ),
    )
    arguments: dict[str, object] = {
        "query": "caf\u00e9",
        "limit": 5,
        "dry_run": False,
        "nested": {"token": "abc"},
        "ignored": "x",
    }
    headers = mirror_param_headers(annotations, arguments)
    assert headers == {
        "Mcp-Param-Query": encode_header_value("caf\u00e9"),
        "Mcp-Param-X-Limit": "5",
        "Mcp-Param-X-Dry-Run": "false",
        "Mcp-Param-X-Token": "abc",
    }
    validate_param_headers(annotations, arguments, headers)
    validate_param_headers(
        annotations,
        arguments,
        {key.lower(): value for key, value in headers.items()},
    )

    missing = mirror_param_headers(annotations, {"query": None, "limit": 1})
    assert missing == {"Mcp-Param-X-Limit": "1"}
    validate_param_headers(annotations, {"query": None, "limit": 1}, missing)
    with pytest.raises(ServerProtocolError) as exc_info:
        validate_param_headers(
            annotations, {"query": None}, {"Mcp-Param-Query": "x"}
        )
    assert exc_info.value.code == MCP_HEADER_MISMATCH
    assert exc_info.value.http_status == 400
    assert exc_info.value.message == "header_mismatch"

    for bad_arguments in (
        {"query": 1},
        {"limit": True},
        {"limit": "5"},
        {"dry_run": 1},
        {"nested": {"token": 2}},
    ):
        with pytest.raises(TransportUnavailable) as exc_info:
            mirror_param_headers(annotations, bad_arguments)
        assert exc_info.value.code == "invalid_arguments"
    # A missing nested segment is omitted rather than treated as an error.
    assert mirror_param_headers(annotations, {"nested": "not-object"}) == {}

    for bad_headers in (
        {},
        {"Mcp-Param-X-Limit": "6"},
        {"Mcp-Param-X-Limit": "5", "Mcp-Param-Query": "wrong"},
        {"Mcp-Param-X-Limit": "5", "Mcp-Param-Query": "=?base64?***?="},
    ):
        with pytest.raises(ServerProtocolError) as exc_info:
            validate_param_headers(
                annotations,
                {"query": "caf\u00e9", "limit": 5, "dry_run": False, "nested": {"token": "abc"}},
                bad_headers,
            )
        assert exc_info.value.code == MCP_HEADER_MISMATCH


def test_sse_parser_basic_multiline_comments_and_finish() -> None:
    parser = SSEParser()
    assert parser.feed_line(": keep-alive\n") is None
    assert parser.feed_line("event: message\r\n") is None
    assert parser.feed_line("id: 42\r\n") is None
    assert parser.feed_line("data: first\r\n") is None
    assert parser.feed_line("data: second\n") is None
    assert parser.feed_line("retry: 1000\n") is None
    assert parser.feed_line("unknown: ignored\n") is None
    event = parser.feed_line("\n")
    assert event == SSEEvent(event="message", data="first\nsecond", id="42")
    assert parser.feed_line("\n") is None
    assert parser.finish() is None

    assert parser.feed_line("data: pending") is None
    assert parser.finish() == SSEEvent(event=None, data="pending", id=None)
    assert parser.finish() is None


def test_sse_parser_limits() -> None:
    parser = SSEParser(max_event_bytes=5)
    assert parser.feed_line("data: 12345\n") is None
    with pytest.raises(TransportUnavailable) as exc_info:
        parser.feed_line("data: 6\n")
    assert exc_info.value.code == "response_too_large"

    parser = SSEParser(max_events=2)
    assert parser.feed_line("data: a\n") is None
    assert parser.feed_line("\n") is not None
    assert parser.feed_line("data: b\n") is None
    assert parser.feed_line("\n") is not None
    assert parser.feed_line("data: c\n") is None
    with pytest.raises(TransportUnavailable) as exc_info:
        parser.feed_line("\n")
    assert exc_info.value.code == "response_too_large"


def test_bound_content_blocks_caps_count_and_truncates_text() -> None:
    blocks: list[object] = [
        {"type": "text", "text": "x"} for _ in range(MAX_CONTENT_BLOCKS + 3)
    ]
    bounded = bound_content_blocks(blocks)
    assert len(bounded) == MAX_CONTENT_BLOCKS
    assert all(block == {"type": "text", "text": "x"} for block in bounded)

    huge = "y" * (MAX_CONTENT_BYTES + 100)
    bounded = bound_content_blocks([{"type": "text", "text": huge}])
    assert len(bounded) == 1
    assert bounded[0]["type"] == "text"
    assert isinstance(bounded[0]["text"], str)
    assert bounded[0]["text"]
    assert huge.startswith(bounded[0]["text"])
    serialized = json.dumps(bounded[0], ensure_ascii=False, separators=(",", ":"))
    assert len(serialized.encode("utf-8")) <= MAX_CONTENT_BYTES

    big_non_text = {"type": "image", "data": "z" * (MAX_CONTENT_BYTES + 1)}
    assert bound_content_blocks([big_non_text]) == ()

    with pytest.raises(TransportUnavailable):
        bound_content_blocks("not-a-list")
    with pytest.raises(TransportUnavailable):
        bound_content_blocks([{"type": "text", "text": "ok"}, "bad"])


def test_parse_call_tool_result_complete_error_and_input_required() -> None:
    outcome = parse_call_tool_result(
        {
            "content": [{"type": "text", "text": "hello"}],
            "structuredContent": {"value": 1},
            "isError": False,
        }
    )
    assert outcome == MCPToolCallOutcome(
        content=({"type": "text", "text": "hello"},),
        structured_content={"value": 1},
        has_structured_content=True,
        is_error=False,
    )

    plain = parse_call_tool_result({"content": []})
    assert plain == MCPToolCallOutcome(
        content=(),
        structured_content=None,
        has_structured_content=False,
        is_error=False,
    )

    with pytest.raises(MCPInputRequired) as exc_info:
        parse_call_tool_result(
            {
                "resultType": "input_required",
                "inputRequests": {"secret": "raw"},
                "requestState": "opaque-state",
            }
        )
    assert exc_info.value.has_input_requests is True
    assert exc_info.value.has_request_state is True
    assert not hasattr(exc_info.value, "inputRequests")
    assert "raw" not in str(exc_info.value)
    assert "opaque-state" not in str(exc_info.value)

    with pytest.raises(MCPInputRequired) as exc_info:
        parse_call_tool_result(
            {"resultType": "input_required", "requestState": "opaque"}
        )
    assert exc_info.value.has_input_requests is False
    assert exc_info.value.has_request_state is True

    for invalid in (
        {"resultType": "input_required"},
        {"resultType": "input_required", "inputRequests": None, "requestState": None},
        {"content": "bad"},
        {"content": [1]},
        {"content": [], "isError": 1},
        {"content": [], "isError": None},
    ):
        with pytest.raises(TransportUnavailable) as exc_info:
            parse_call_tool_result(invalid)
        assert exc_info.value.code == "transport_invalid_response"


def test_error_result_and_coerce_tool_outcome() -> None:
    error = MCPToolErrorResult(content=({"type": "text", "text": "denied"},))
    assert error.as_dict() == {
        "isError": True,
        "content": [{"type": "text", "text": "denied"}],
    }
    outcome = MCPToolCallOutcome()
    assert coerce_tool_outcome(outcome) is outcome
    coerced = coerce_tool_outcome({"state": "ok"})
    assert coerced.structured_content == {"state": "ok"}
    assert coerced.has_structured_content is True
    coerced_error = coerce_tool_outcome(error)
    assert coerced_error == MCPToolCallOutcome(
        content=({"type": "text", "text": "denied"},),
        is_error=True,
    )
    with pytest.raises(TransportUnavailable):
        coerce_tool_outcome("bad")


def test_server_helpers() -> None:
    profile = ServerProfile(name="pda-test", version="0.1.0")
    assert server_capabilities() == {
        "tools": {},
        "experimental": {"widgets": {}},
    }
    assert server_capabilities(widgets=False) == {"tools": {}}

    legacy_default = legacy_initialize_result(profile)
    assert legacy_default == {
        "protocolVersion": PROTOCOL_VERSION_LEGACY,
        "capabilities": {"tools": {}, "experimental": {"widgets": {}}},
        "serverInfo": {"name": "pda-test", "version": "0.1.0"},
    }
    legacy_alt = legacy_initialize_result(profile, PROTOCOL_VERSION_LEGACY_ALT)
    assert legacy_alt["protocolVersion"] == PROTOCOL_VERSION_LEGACY_ALT
    legacy_unknown = legacy_initialize_result(profile, PROTOCOL_VERSION_LATEST)
    assert legacy_unknown["protocolVersion"] == PROTOCOL_VERSION_LEGACY

    discovered = discover_result(profile)
    assert discovered["resultType"] == "complete"
    assert discovered["supportedVersions"] == list(SERVER_SUPPORTED_VERSIONS)
    assert discovered["capabilities"] == {
        "tools": {},
        "experimental": {"widgets": {}},
    }
    assert discovered["_meta"] == {
        META_SERVER_INFO: {"name": "pda-test", "version": "0.1.0"}
    }
    assert discovered["ttlMs"] == 60_000
    assert discovered["cacheScope"] == "private"

    tool = {
        "name": "status",
        "description": "read",
        "inputSchema": {"type": "object"},
        "effect": "read",
        "schema_hash": "abc",
    }
    listed = tools_list_result([tool], profile)
    assert listed["resultType"] == "complete"
    assert listed["ttlMs"] == 60_000
    assert listed["cacheScope"] == "private"
    assert listed["tools"] == [
        {
            "name": "status",
            "description": "read",
            "inputSchema": {"type": "object"},
            "_meta": {PDA_META_TOOL_EFFECT: "read"},
        }
    ]
    assert "effect" not in tool or tool["effect"] == "read"

    assert widgets_list_result([{"widget_id": "card"}]) == {
        "resultType": "complete",
        "widgets": [{"widget_id": "card"}],
    }
    assert call_tool_result({"state": "ok"}) == {
        "resultType": "complete",
        "content": [{"type": "text", "text": '{"state": "ok"}'}],
        "structuredContent": {"state": "ok"},
    }
    assert call_tool_error_result("denied") == {
        "resultType": "complete",
        "isError": True,
        "content": [{"type": "text", "text": "denied"}],
    }


def test_wire_tool_definition_preserves_existing_meta_and_does_not_mutate() -> None:
    tool: dict[str, object] = {
        "name": "status",
        "effect": "write",
        "schema_hash": "hash",
        "_meta": {"existing": 1},
    }
    wired = wire_tool_definition(tool)
    assert wired == {
        "name": "status",
        "_meta": {"existing": 1, PDA_META_TOOL_EFFECT: "write"},
    }
    assert tool["effect"] == "write"
    assert tool["schema_hash"] == "hash"
    assert wire_tool_definition({"name": "plain"}) == {"name": "plain"}


def test_classify_tool_failure() -> None:
    assert classify_tool_failure(
        ServerProtocolError(JSONRPC_INVALID_PARAMS, message="invalid_params")
    ) == ("jsonrpc", "invalid_params")
    assert classify_tool_failure(TransportUnavailable("method_not_found")) == (
        "jsonrpc",
        "method_not_found",
    )
    assert classify_tool_failure(TransportUnavailable("invalid_timezone")) == (
        "is_error",
        "invalid_timezone",
    )
    assert classify_tool_failure(ValueError("secret")) == (
        "is_error",
        "invalid_arguments",
    )
    assert classify_tool_failure(KeyError("secret")) == (
        "is_error",
        "invalid_arguments",
    )
    assert classify_tool_failure(RuntimeError("secret")) == (
        "internal",
        "internal_error",
    )


def test_validate_http_origin() -> None:
    validate_http_origin(None, set())
    validate_http_origin("https://allowed.example", {"https://allowed.example"})
    for origin, allowed in (
        ("null", {"null"}),
        ("https://evil.example", {"https://allowed.example"}),
        ("https://allowed.example", set()),
    ):
        with pytest.raises(ServerProtocolError) as exc_info:
            validate_http_origin(origin, allowed)
        assert exc_info.value.code == JSONRPC_INVALID_REQUEST
        assert exc_info.value.http_status == 403
        assert exc_info.value.message == "origin_not_allowed"


def test_request_is_latest_and_validate_latest_request_meta_and_headers() -> None:
    latest = _latest_request()
    assert request_is_latest(latest) is True
    assert request_is_latest(
        latest,
        {
            MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LATEST,
            MCP_METHOD_HEADER: "server/discover",
        },
    ) is True
    assert request_is_latest(
        latest, {MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LEGACY}
    ) is False
    assert request_is_latest(parse_jsonrpc_message(request_envelope(1, "ping"))) is False
    assert request_is_latest(
        _latest_request(version="")
    ) is False

    assert validate_latest_request(latest) == PROTOCOL_VERSION_LATEST
    assert (
        validate_latest_request(
            _latest_request(version=PROTOCOL_VERSION_LEGACY),
        )
        == PROTOCOL_VERSION_LEGACY
    )

    headers = {
        MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LATEST,
        MCP_METHOD_HEADER: "server/discover",
    }
    assert validate_latest_request(latest, headers=headers) == PROTOCOL_VERSION_LATEST
    # Header names are case-insensitive.
    assert (
        validate_latest_request(
            latest,
            headers={
                "mcp-protocol-version": PROTOCOL_VERSION_LATEST,
                "MCP-METHOD": "server/discover",
            },
        )
        == PROTOCOL_VERSION_LATEST
    )

    for bad_headers in (
        {},
        {MCP_METHOD_HEADER: "server/discover"},
        {
            MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LEGACY,
            MCP_METHOD_HEADER: "server/discover",
        },
        {
            MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LATEST,
            MCP_METHOD_HEADER: "tools/list",
        },
    ):
        with pytest.raises(ServerProtocolError) as exc_info:
            validate_latest_request(latest, headers=bad_headers)
        assert exc_info.value.code == MCP_HEADER_MISMATCH
        assert exc_info.value.http_status == 400
        assert exc_info.value.message == "header_mismatch"

    for method, params_key, params_value in (
        ("tools/call", "name", "my_tool"),
        ("prompts/get", "name", "my prompt"),
        ("resources/read", "uri", "file:///a b"),
    ):
        request = _latest_request(method, params={params_key: params_value})
        name_headers = {
            MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LATEST,
            MCP_METHOD_HEADER: method,
            MCP_NAME_HEADER: encode_mcp_name(params_value),
        }
        assert validate_latest_request(request, headers=name_headers) == (
            PROTOCOL_VERSION_LATEST
        )
        with pytest.raises(ServerProtocolError) as exc_info:
            validate_latest_request(
                request,
                headers={
                    MCP_PROTOCOL_VERSION_HEADER: PROTOCOL_VERSION_LATEST,
                    MCP_METHOD_HEADER: method,
                },
            )
        assert exc_info.value.code == MCP_HEADER_MISMATCH
        with pytest.raises(ServerProtocolError) as exc_info:
            validate_latest_request(
                request,
                headers={
                    **name_headers,
                    MCP_NAME_HEADER: "wrong",
                },
            )
        assert exc_info.value.code == MCP_HEADER_MISMATCH


def test_validate_latest_request_meta_errors_and_unsupported_version() -> None:
    for params in (
        {},
        {"_meta": None},
        {"_meta": {}},
        {"_meta": {META_CLIENT_CAPABILITIES: {}}},
        {"_meta": {META_PROTOCOL_VERSION: PROTOCOL_VERSION_LATEST}},
        {"_meta": {META_PROTOCOL_VERSION: "", META_CLIENT_CAPABILITIES: {}}},
        {"_meta": {META_PROTOCOL_VERSION: 1, META_CLIENT_CAPABILITIES: {}}},
        {"_meta": {META_PROTOCOL_VERSION: PROTOCOL_VERSION_LATEST, META_CLIENT_CAPABILITIES: []}},
    ):
        request = parse_jsonrpc_message(request_envelope(1, "tools/list", params))
        with pytest.raises(ServerProtocolError) as exc_info:
            validate_latest_request(request)
        assert exc_info.value.code == JSONRPC_INVALID_PARAMS
        assert exc_info.value.http_status == 400
        assert exc_info.value.message == "invalid_params"

    request = _latest_request(version="2099-01-01")
    with pytest.raises(ServerProtocolError) as exc_info:
        validate_latest_request(request)
    assert exc_info.value.code == MCP_UNSUPPORTED_PROTOCOL_VERSION
    assert exc_info.value.http_status == 400
    assert exc_info.value.message == "unsupported_protocol_version"
    assert exc_info.value.data == {
        "supported": list(SERVER_SUPPORTED_VERSIONS),
        "requested": "2099-01-01",
    }

    # Meta validation precedes header validation.
    malformed = parse_jsonrpc_message(request_envelope(1, "tools/list", {}))
    with pytest.raises(ServerProtocolError) as exc_info:
        validate_latest_request(malformed, headers={})
    assert exc_info.value.code == JSONRPC_INVALID_PARAMS

    # Header checks precede unsupported-version checks.
    with pytest.raises(ServerProtocolError) as exc_info:
        validate_latest_request(
            _latest_request(version="2099-01-01"),
            headers={
                MCP_PROTOCOL_VERSION_HEADER: "2099-01-01",
                MCP_METHOD_HEADER: "server/discover",
            },
        )
    assert exc_info.value.code == MCP_UNSUPPORTED_PROTOCOL_VERSION


def test_response_cache_hints_ttl_scope_eviction_and_key() -> None:
    cache = ResponseCache(max_entries=2)
    assert cache.parse_hints({}) == (0.0, "private")
    assert cache.parse_hints({"ttlMs": 1500, "cacheScope": "public"}) == (
        1500.0,
        "public",
    )
    assert cache.parse_hints({"ttlMs": True, "cacheScope": "public"}) == (
        0.0,
        "public",
    )
    assert cache.parse_hints({"ttlMs": "100", "cacheScope": "other"}) == (
        0.0,
        "private",
    )
    assert cache.parse_hints({"ttlMs": -5, "cacheScope": "private"}) == (
        0.0,
        "private",
    )

    key1 = cache.key(
        endpoint="https://mcp.example.test",
        protocol_version=PROTOCOL_VERSION_LATEST,
        method="tools/list",
        params={"a": 1, "b": 2},
        auth_context_key="auth-a",
    )
    key1_reordered = cache.key(
        endpoint="https://mcp.example.test",
        protocol_version=PROTOCOL_VERSION_LATEST,
        method="tools/list",
        params={"b": 2, "a": 1},
        auth_context_key="auth-a",
    )
    key2 = cache.key(
        endpoint="https://mcp.example.test",
        protocol_version=PROTOCOL_VERSION_LATEST,
        method="tools/list",
        params={"cursor": "next"},
        auth_context_key="auth-a",
    )
    key_other_auth = cache.key(
        endpoint="https://mcp.example.test",
        protocol_version=PROTOCOL_VERSION_LATEST,
        method="tools/list",
        params={"a": 1, "b": 2},
        auth_context_key="auth-b",
    )
    assert key1 == key1_reordered
    assert key1 != key2
    assert key1 != key_other_auth

    assert cache.get(key1) is None
    cache.put(key1, {"tools": []}, ttl_ms=0)
    assert cache.get(key1) is None
    cache.put(key1, {"tools": []}, ttl_ms=10_000)
    assert cache.get(key1) == {"tools": []}
    cache.put(key2, {"tools": ["b"]}, ttl_ms=10_000)
    assert cache.get(key2) == {"tools": ["b"]}
    assert cache.get(key1) == {"tools": []}

    # LRU: key1 was accessed most recently, so inserting key3 evicts key2.
    cache.put("key3", {"tools": ["c"]}, ttl_ms=10_000)
    assert cache.get(key2) is None
    assert cache.get(key1) == {"tools": []}
    assert cache.get("key3") == {"tools": ["c"]}

    cache.put("short", "value", ttl_ms=1)
    time.sleep(0.01)
    assert cache.get("short") is None
    cache.clear()
    assert cache.get(key1) is None


def test_response_cache_thread_safety() -> None:
    cache = ResponseCache(max_entries=128)
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            for i in range(50):
                key = ("k", index, i)
                cache.put(key, index, ttl_ms=10_000)
                assert cache.get(key) == index
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []


def test_parse_get_prompt_result_bounds_messages_and_omits_binary_data() -> None:
    result = parse_get_prompt_result(
        {
            "resultType": "complete",
            "description": "review prompt",
            "messages": [
                {
                    "role": "user",
                    "content": {"type": "text", "text": "hello"},
                },
                {
                    "role": "assistant",
                    "content": {
                        "type": "image",
                        "mimeType": "image/png",
                        "data": "A" * 1000,
                    },
                },
                {
                    "role": "user",
                    "content": {
                        "type": "resource",
                        "resource": {
                            "uri": "file:///a.txt",
                            "mimeType": "text/plain",
                            "text": "content",
                        },
                    },
                },
            ],
        }
    )
    assert isinstance(result, MCPPromptResult)
    payload = result.as_dict()
    assert payload["description"] == "review prompt"
    assert len(payload["messages"]) == 3
    assert payload["messages"][0]["content"] == {"type": "text", "text": "hello"}
    assert payload["messages"][1]["content"] == {
        "type": "image",
        "omitted": True,
        "mime_type": "image/png",
    }
    assert "data" not in payload["messages"][1]["content"]
    assert payload["messages"][2]["content"]["resource"]["text"] == "content"
    assert payload["truncated"] is False


def test_parse_get_prompt_result_truncates_to_primitive_budget() -> None:
    result = parse_get_prompt_result(
        {
            "resultType": "complete",
            "messages": [
                {
                    "role": "user",
                    "content": {"type": "text", "text": "x" * 20_000},
                }
            ],
        }
    )
    assert result.truncated is True
    assert len(json.dumps(result.as_dict()).encode("utf-8")) <= MAX_PRIMITIVE_RESULT_BYTES


def test_parse_get_prompt_and_resource_results_reject_input_required() -> None:
    with pytest.raises(MCPInputRequired):
        parse_get_prompt_result(
            {"resultType": "input_required", "requestState": "opaque"}
        )
    with pytest.raises(MCPInputRequired):
        parse_read_resource_result(
            {"resultType": "input_required", "requestState": "opaque"}
        )


def test_parse_read_resource_result_bounds_and_omits_blob() -> None:
    result = parse_read_resource_result(
        {
            "resultType": "complete",
            "contents": [
                {
                    "uri": "file:///a.txt",
                    "mimeType": "text/plain",
                    "text": "hello",
                },
                {
                    "uri": "file:///b.png",
                    "mimeType": "image/png",
                    "blob": "A" * 1000,
                },
            ],
        }
    )
    assert isinstance(result, MCPResourceResult)
    payload = result.as_dict()
    assert payload["contents"][0] == {
        "uri": "file:///a.txt",
        "mime_type": "text/plain",
        "text": "hello",
    }
    assert payload["contents"][1] == {
        "uri": "file:///b.png",
        "mime_type": "image/png",
        "omitted": True,
    }
    assert "blob" not in payload["contents"][1]

    huge = parse_read_resource_result(
        {
            "resultType": "complete",
            "contents": [
                {
                    "uri": "file:///huge.txt",
                    "mimeType": "text/plain",
                    "text": "x" * 20_000,
                }
            ],
        }
    )
    assert huge.truncated is True
    assert (
        len(json.dumps(huge.as_dict()).encode("utf-8"))
        <= MAX_PRIMITIVE_RESULT_BYTES
    )
