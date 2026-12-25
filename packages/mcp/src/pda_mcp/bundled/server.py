"""Shared contracts for bundled MCP servers (ADR-025)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from pda_mcp.model import canonical_hash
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


def dispatch(server: BundledServer, request: Mapping[str, Any]) -> dict[str, object]:
    """Dispatch one MCP method; callers wrap the result in their transport frame."""
    method = request.get("method")
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "experimental": {"widgets": {}}},
            "serverInfo": {"name": server.name, "version": "0.1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": server.list_tools()}
    if method == "widgets/list":
        return {"widgets": server.list_widgets()}
    if method == "tools/call":
        params = request.get("params")
        if not isinstance(params, Mapping):
            raise TransportUnavailable("invalid_arguments")
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(arguments, Mapping):
            raise TransportUnavailable("invalid_arguments")
        return server.call_tool(name, arguments)
    raise TransportUnavailable("method_not_found")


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
        return dispatch(self.server, request)


__all__ = [
    "BundledServer",
    "MemoryBundledClient",
    "StrictModel",
    "build_tool_spec",
    "dispatch",
    "validate_arguments",
]
