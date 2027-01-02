"""Synthetic STDIO MCP server with long identifiers for browser layout E2E.

Used by the real-server Playwright harness (issue #458) to verify that long
tool/widget identifiers and STDIO metadata wrap inside integration cards on
mobile. It implements the shared bundled MCP STDIO contract and exposes only
synthetic identifiers; it never touches external services or user data.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pda_mcp.bundled.__main__ import serve_stdio
from pda_mcp.bundled.server import StrictModel, build_tool_spec, validate_arguments
from pda_mcp.transports import TransportUnavailable
from pda_security.tools import Effect

LONG_TOOL_NAME = (
    "synthetic_very_long_underscore_joined_tool_name_for_mobile_layout_"
    "overflow_regression_check_alpha_beta_gamma_0123456789"
)
LONG_WIDGET_ID = "synthetic.long_widget_identifier_for_mobile_overflow_regression"


class _LongToolArguments(StrictModel):
    pass


class _LongToolResult(StrictModel):
    ok: bool = True


class LongToolsFixtureServer:
    @property
    def name(self) -> str:
        return "pda-long-tools-fixture"

    def list_tools(self) -> list[dict[str, object]]:
        return [
            build_tool_spec(
                name=LONG_TOOL_NAME,
                description="Synthetic tool used to verify long tool name wrapping.",
                effect=Effect.SERVER_READ,
                input_model=_LongToolArguments,
                output_model=_LongToolResult,
            )
        ]

    def list_widgets(self) -> list[dict[str, object]]:
        return [
            {
                "widget_id": LONG_WIDGET_ID,
                "mode": "template",
                "template": "<section><p>{{ message }}</p></section>",
                "params_schema": {
                    "type": "object",
                    "required": ["message"],
                    "properties": {"message": {"type": "string"}},
                },
                "version": 1,
            }
        ]

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, object]:
        if name != LONG_TOOL_NAME:
            raise TransportUnavailable("tool_unavailable")
        validate_arguments(_LongToolArguments, arguments)
        return {"ok": True}


if __name__ == "__main__":
    raise SystemExit(serve_stdio(LongToolsFixtureServer()))
