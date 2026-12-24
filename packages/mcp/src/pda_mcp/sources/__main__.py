"""STDIO entry point. Each invocation can open only the named source profile."""

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from pda_mcp.model import Identifier
from pda_mcp.transports import TransportUnavailable

from .config import Target
from .server import SourceServer


class Profile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    source: str
    resource: Identifier
    target: Target
    enabled: bool = True
    writable: bool = False


def load_server(name: str) -> SourceServer:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
        raise ValueError("invalid_profile")
    root = (Path(sys.prefix) / "etc" / "pda-sources").resolve(strict=True)
    directory = (root / name).resolve(strict=True)
    if directory.parent != root or directory.name != name:
        raise ValueError("invalid_profile")
    profile = Profile.model_validate_json((directory / "source.json").read_bytes())
    if profile.target.token is not None:
        raise ValueError("use_separate_token_file")
    secret = directory / "token"
    target = profile.target
    if secret.exists():
        target = Target(
            **target.model_dump(),
            token=secret.read_text(encoding="utf-8").rstrip("\r\n"),
        )
    return SourceServer(
        source=profile.source,
        resource=profile.resource,
        target=target,
        enabled=profile.enabled,
        writable=profile.writable,
    )


async def dispatch(server: SourceServer, request: dict[str, Any]) -> dict[str, object]:
    match request["method"]:
        case "tools/list":
            return {"tools": await server.list_tools()}
        case "widgets/list":
            return {"widgets": await server.list_widgets()}
        case "tools/call":
            params = request["params"]
            result = await server.call_tool(params["name"], params["arguments"])
            if "jsonrpc" in request:
                return {
                    "content": [
                        {"type": "text", "text": json.dumps(result, ensure_ascii=False)}
                    ],
                    "structuredContent": result,
                }
            return result
        case "ping":
            return {}
        case _:
            raise ValueError("method_not_found")


async def serve(name: str) -> int:
    initialized = ready = False
    while line := sys.stdin.buffer.readline(65537):
        if len(line) > 65536:
            return 1
        request = json.loads(line)
        # The existing PDA manager sends one unframed method then EOF per process.
        if "jsonrpc" not in request:
            print(
                json.dumps({"result": await dispatch(load_server(name), request)}),
                flush=True,
            )
            return 0
        if request["jsonrpc"] != "2.0":
            return 1
        method = request["method"]
        if "id" not in request:
            if method == "notifications/initialized" and initialized:
                ready = True
            continue
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            server = load_server(name)
            if method == "initialize" and not initialized:
                reply["result"] = {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}, "experimental": {"widgets": {}}},
                    "serverInfo": {"name": "pda-" + server.source, "version": "0.1.0"},
                }
                initialized = True
            elif ready or method == "ping":
                reply["result"] = await dispatch(server, request)
            else:
                raise ValueError("not_initialized")
        except TransportUnavailable as exc:
            reply["error"] = {"code": -32000, "message": str(exc)}
        except ValueError, KeyError, TypeError:
            reply["error"] = {"code": -32602, "message": "invalid_request"}
        print(json.dumps(reply), flush=True)
    return 0


def main() -> int:
    if len(sys.argv) != 2:
        return 1
    try:
        return asyncio.run(serve(sys.argv[1]))
    except KeyError, ValueError, RuntimeError, TypeError, OSError, AttributeError:
        # STDIO is protocol-only. Raw configuration or service errors may contain secrets.
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
