"""Run independent MCP executables without contacting any upstream."""

import asyncio
import json
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import IntegrationCreate, IntegrationKind, MCPServerUnavailable
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import build_transport


def test_stdio_process_exposes_only_its_profile_and_never_its_secret() -> None:
    async def exercise(profile: Path) -> None:
        (profile / "source.json").write_text(
            json.dumps(
                {
                    "source": "http",
                    "resource": "health",
                    "target": {
                        "endpoint": "https://site.test/health",
                        "address": "192.0.2.44",
                    },
                }
            )
        )
        (profile / "token").write_text("private-bearer")
        command = shutil.which("pda-source")
        assert command
        allowed = frozenset({command})
        manager = MCPManager(
            InMemoryIntegrationStore(),
            command_allowlist=allowed,
            transport_factory=lambda item, secret: build_transport(
                item, command_allowlist=allowed, secret=secret
            ),
        )
        owner = uuid4()
        item = await manager.register(
            owner,
            IntegrationCreate(
                label="health",
                kind=IntegrationKind.MCP_STDIO,
                command=command,
                args=(profile.name,),
                widget_enabled=True,
            ),
        )
        tools = await manager.list_tools(owner, item.id)
        widgets = await manager.list_widgets(owner, item.id)
        assert [t.name for t in tools] == ["http.read"]
        assert [w.widget_id for w in widgets] == ["http.result"]
        assert "private-bearer" not in str((item, tools, widgets))
        with pytest.raises(MCPServerUnavailable):
            await manager.call_tool(
                owner, item.id, "knowledge.search", {"resource": "health"}
            )
        with pytest.raises(MCPServerUnavailable):
            await manager.call_tool(owner, item.id, "http.read", {"resource": "other"})

    root = Path(sys.prefix) / "etc" / "pda-sources"
    root.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=root) as folder:
        asyncio.run(exercise(Path(folder)))


def test_ssh_profile_cannot_borrow_a_different_profiles_key(
    tmp_path, monkeypatch
) -> None:
    from pda_mcp.sources.__main__ import load_server

    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    root = tmp_path / "etc" / "pda-sources"
    profile = root / "alpha"
    profile.mkdir(parents=True)
    (root / "beta").mkdir()
    (root / "beta" / "key").write_text("synthetic")
    (profile / "known_hosts").write_text("synthetic")
    (profile / "source.json").write_text(
        json.dumps(
            {
                "source": "ssh",
                "resource": "node",
                "target": {
                    "endpoint": "ssh://node.test",
                    "address": "192.0.2.8",
                    "options": {
                        "identity_file": str(root / "beta" / "key"),
                        "known_hosts": str(profile / "known_hosts"),
                    },
                },
            }
        )
    )
    with pytest.raises(ValueError, match="profile"):
        load_server("alpha")


def test_stdio_handshake_then_tool_discovery_and_denial_without_leaking_secrets() -> (
    None
):
    import subprocess

    root = Path(sys.prefix) / "etc" / "pda-sources"
    root.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=root) as folder:
        profile = Path(folder)
        (profile / "token").write_text("only-for-weather")
        (profile / "source.json").write_text(
            json.dumps(
                {
                    "source": "weather",
                    "resource": "office",
                    "target": {
                        "endpoint": "https://forecast.test/v1/forecast",
                        "address": "192.0.2.40",
                        "options": {"latitude": "37", "longitude": "127"},
                    },
                }
            )
        )
        commands = [
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "mail.read",
                    "arguments": {"resource": "office", "uid": "12"},
                },
            },
            {"id": 4, "method": "widgets/list"},
        ]
        command = shutil.which("pda-source")
        assert command
        result = subprocess.run(
            [command, profile.name],
            input="".join(json.dumps({"jsonrpc": "2.0", **c}) + "\n" for c in commands),
            text=True,
            capture_output=True,
            timeout=10,
            check=True,
        )
        assert "only-for-weather" not in result.stdout + result.stderr
        init, tools, denied, widgets = map(json.loads, result.stdout.splitlines())
        assert init["result"]["serverInfo"]["name"] == "pda-weather"
        assert [t["name"] for t in tools["result"]["tools"]] == ["weather.current"]
        assert denied["error"]["message"] == "source_scope_denied"
        assert widgets["result"]["widgets"][0]["widget_id"] == "weather.result"
