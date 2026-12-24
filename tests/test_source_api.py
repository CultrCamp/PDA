"""Authenticated tool proposals and execution with a real isolated STDIO profile."""

import json
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from pda_api.tools import install_tools
from pda_mcp.manager import MCPManager
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import build_transport
from pda_persistence.tools import MemoryToolStore
from test_auth import ORIGIN, Authenticator, fixture, setup
from test_tool_policy import tool_post


def test_owner_can_call_a_scoped_local_knowledge_source_and_cannot_retarget_it():
    app, auth, token = fixture(attempt_limit=200)
    store = MemoryToolStore()
    install_tools(app, app.state.auth, store)
    command = shutil.which("pda-source")
    assert command
    commands = frozenset({command})
    app.state.mcp_manager = MCPManager(
        InMemoryIntegrationStore(),
        command_allowlist=commands,
        transport_factory=lambda item, secret: build_transport(
            item, command_allowlist=commands, secret=secret
        ),
    )
    search = AsyncMock(
        return_value=SimpleNamespace(
            hits=[
                SimpleNamespace(
                    document_id="doc1",
                    title="Guide",
                    text="Hello",
                    area="knowledge",
                    scope_kind="owner_shared",
                    character_id=None,
                )
            ]
        )
    )
    app.state.hybrid_search = SimpleNamespace(search=search)
    root = Path(sys.prefix) / "etc" / "pda-sources"
    root.mkdir(exist_ok=True, parents=True)
    with (
        TemporaryDirectory(dir=root) as folder,
        TestClient(app, base_url=ORIGIN) as client,
    ):
        assert setup(client, token, Authenticator()).status_code == 200
        profile = Path(folder)

        def configure(area):
            (profile / "source.json").write_text(
                json.dumps(
                    {
                        "source": "knowledge",
                        "resource": "docs",
                        "target": {
                            "endpoint": "knowledge://shared",
                            "options": {"collection": area},
                        },
                    }
                )
            )

        configure("knowledge")
        registered = client.post(
            "/api/v1/integrations",
            json={
                "kind": "mcp_stdio",
                "label": "kb",
                "command": command,
                "args": [profile.name],
            },
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "") or "",
            },
        )
        assert registered.status_code == 201
        body = {
            "tool_id": registered.json()["id"] + ".knowledge.search",
            "arguments": {"resource_id": "docs", "fields": {"query": "hi"}},
        }
        proposal = tool_post(client, body=body)
        assert proposal.status_code == 201, proposal.text
        path = "/" + proposal.json()["id"] + "/execution"
        response = tool_post(client, path, body)
        assert response.json()["result"]["data"]["results"] == [
            {"id": "doc1", "title": "Guide", "snippet": "Hello"}
        ]
        assert search.await_args is not None
        grant = search.await_args.args[0]
        assert (
            grant.owner_id == auth.state.owner_id and grant.scope_mode == "shared_only"
        )
        assert grant.allowed_areas == {"knowledge"}
        proposal = tool_post(client, body=body)
        configure("infrastructure")
        denied = tool_post(client, "/" + proposal.json()["id"] + "/execution", body)
        assert denied.status_code == 409
        assert denied.json()["code"] == "tool_definition_changed"
        search.assert_awaited_once()
