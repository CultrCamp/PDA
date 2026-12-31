"""Run independent MCP executables without contacting any upstream."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from pda_mcp.protocol import (
    META_CLIENT_CAPABILITIES,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    PROTOCOL_VERSION_LATEST,
)

LATEST = PROTOCOL_VERSION_LATEST


def _write_profile(
    profile: Path,
    *,
    source: str,
    resource: str,
    target: dict[str, object],
    token: str | None = None,
) -> None:
    (profile / "source.json").write_text(
        json.dumps(
            {
                "source": source,
                "resource": resource,
                "target": target,
            }
        )
    )
    if token is not None:
        (profile / "token").write_text(token)


def _latest(
    request_id: int,
    method: str,
    params: dict[str, object] | None = None,
) -> dict[str, object]:
    body = dict(params or {})
    body["_meta"] = {
        META_PROTOCOL_VERSION: LATEST,
        META_CLIENT_CAPABILITIES: {},
    }
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": body,
    }


def _run_lines(
    profile: Path, lines: list[str]
) -> subprocess.CompletedProcess[str]:
    command = shutil.which("pda-source")
    assert command
    return subprocess.run(
        [command, profile.name],
        input="".join(line + "\n" for line in lines),
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )


def _run_messages(
    profile: Path, messages: list[dict[str, object]]
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, object]]]:
    result = _run_lines(profile, [json.dumps(message) for message in messages])
    return result, [json.loads(line) for line in result.stdout.splitlines()]


def _hit(collection: str = "knowledge") -> dict[str, object]:
    return {
        "id": "doc1",
        "title": "Guide",
        "snippet": "Hello",
        "collection": collection,
        "scope": "owner_shared",
        "character_id": None,
    }


def test_stdio_process_exposes_only_its_profile_and_never_its_secret() -> None:
    root = Path(sys.prefix) / "etc" / "pda-sources"
    root.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=root) as folder:
        profile = Path(folder)
        _write_profile(
            profile,
            source="weather",
            resource="office",
            target={
                "endpoint": "https://forecast.test/v1/forecast",
                "address": "192.0.2.40",
                "options": {"latitude": "37", "longitude": "127"},
            },
            token="private-bearer",
        )
        messages = [
            _latest(1, "server/discover"),
            _latest(2, "tools/list"),
            _latest(3, "widgets/list"),
            _latest(
                4,
                "tools/call",
                {
                    "name": "mail.read",
                    "arguments": {"resource": "office", "uid": "12"},
                },
            ),
            _latest(
                5,
                "tools/call",
                {
                    "name": "weather.current",
                    "arguments": {"resource": "other"},
                },
            ),
            _latest(
                6,
                "tools/call",
                {
                    "name": "weather.current",
                    "arguments": {"resource": "office", "extra": "x"},
                },
            ),
            _latest(
                7,
                "tools/call",
                {"name": "bogus.tool", "arguments": {"resource": "office"}},
            ),
            _latest(8, "does/not_exist"),
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": 2},
            },
        ]
        result, replies = _run_messages(profile, messages)
        assert "private-bearer" not in result.stdout + result.stderr
        assert len(replies) == 8
        (
            discover,
            tools,
            widgets,
            denied,
            wrong_resource,
            invalid_args,
            unknown_tool,
            unknown_method,
        ) = replies

        discovered = discover["result"]
        assert discovered["resultType"] == "complete"
        assert discovered["supportedVersions"] == ["2026-07-28", "2025-06-18"]
        assert discovered["capabilities"] == {
            "tools": {},
            "experimental": {"widgets": {}},
        }
        assert discovered["_meta"][META_SERVER_INFO] == {
            "name": "pda-source",
            "version": "0.1.0",
        }
        assert discovered["ttlMs"] == 60_000
        assert discovered["cacheScope"] == "private"

        listed = tools["result"]
        assert listed["resultType"] == "complete"
        assert listed["ttlMs"] == 60_000
        assert listed["cacheScope"] == "private"
        (tool,) = listed["tools"]
        assert tool["name"] == "weather.current"
        assert "schema_hash" not in tool
        assert "effect" not in tool

        widget_result = widgets["result"]
        assert widget_result["resultType"] == "complete"
        assert widget_result["widgets"][0]["widget_id"] == "weather.result"

        assert denied["result"]["resultType"] == "complete"
        assert denied["result"]["isError"] is True
        assert denied["result"]["content"] == [
            {"type": "text", "text": "source_scope_denied"}
        ]
        assert "structuredContent" not in denied["result"]
        assert wrong_resource["result"]["isError"] is True
        assert wrong_resource["result"]["content"][0]["text"] == (
            "source_scope_denied"
        )
        assert invalid_args["result"]["isError"] is True
        assert invalid_args["result"]["content"][0]["text"] == (
            "invalid_source_arguments"
        )
        assert unknown_tool["error"]["code"] == -32602
        assert unknown_tool["error"]["message"] == "unknown_tool"
        assert unknown_method["error"]["code"] == -32601


def test_stdio_latest_validation_errors_and_knowledge_hits() -> None:
    root = Path(sys.prefix) / "etc" / "pda-sources"
    root.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=root) as folder:
        profile = Path(folder)
        _write_profile(
            profile,
            source="knowledge",
            resource="docs",
            target={
                "endpoint": "knowledge://shared",
                "options": {"collection": "knowledge"},
            },
        )
        hit = _hit()
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "server/discover",
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {
                    "_meta": {META_PROTOCOL_VERSION: LATEST},
                },
            },
            _latest(3, "tools/list", {"cursor": "next"}),
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/list",
                "params": {
                    "_meta": {
                        META_PROTOCOL_VERSION: "2099-01-01",
                        META_CLIENT_CAPABILITIES: {},
                    }
                },
            },
            _latest(5, "tools/list"),
            _latest(
                6,
                "tools/call",
                {
                    "name": "knowledge.search",
                    "arguments": {
                        "resource": "docs",
                        "query": "hi",
                        "_pda_hits": [hit],
                    },
                },
            ),
            _latest(
                7,
                "tools/call",
                {
                    "name": "knowledge.search",
                    "arguments": {
                        "resource": "docs",
                        "query": "hi",
                        "extra": "x",
                        "_pda_hits": [hit],
                    },
                },
            ),
            _latest(
                8,
                "tools/call",
                {
                    "name": "knowledge.search",
                    "arguments": {"resource": "docs", "query": "hi"},
                },
            ),
            _latest(
                9,
                "tools/call",
                {
                    "name": "knowledge.search",
                    "arguments": {
                        "resource": "other",
                        "query": "hi",
                        "_pda_hits": [hit],
                    },
                },
            ),
            _latest(10, "tools/call", {"name": "", "arguments": {}}),
            _latest(
                11,
                "tools/call",
                {"name": "knowledge.search", "arguments": []},
            ),
        ]
        _, replies = _run_messages(profile, messages)
        assert len(replies) == 11
        (
            missing_meta,
            malformed_meta,
            cursor,
            unsupported,
            listed,
            success,
            invalid_args,
            missing_hits,
            scope_denied,
            bad_name,
            bad_arguments,
        ) = replies

        assert missing_meta["error"]["code"] == -32602
        assert malformed_meta["error"]["code"] == -32602
        assert cursor["error"]["code"] == -32602
        assert unsupported["error"]["code"] == -32022
        assert unsupported["error"]["data"] == {
            "supported": ["2026-07-28", "2025-06-18"],
            "requested": "2099-01-01",
        }

        (tool,) = listed["result"]["tools"]
        assert tool["name"] == "knowledge.search"
        assert "schema_hash" not in tool

        value = success["result"]
        expected = {
            "source": "knowledge",
            "resource": "docs",
            "data": {"results": [{"id": "doc1", "title": "Guide", "snippet": "Hello"}]},
        }
        assert value["resultType"] == "complete"
        assert value["structuredContent"] == expected
        assert json.loads(value["content"][0]["text"]) == expected
        assert "isError" not in value

        assert invalid_args["result"]["isError"] is True
        assert invalid_args["result"]["content"][0]["text"] == (
            "invalid_source_arguments"
        )
        assert missing_hits["result"]["isError"] is True
        assert missing_hits["result"]["content"][0]["text"] == (
            "invalid_arguments"
        )
        assert scope_denied["result"]["isError"] is True
        assert scope_denied["result"]["content"][0]["text"] == (
            "source_scope_denied"
        )
        assert bad_name["error"]["code"] == -32602
        assert bad_arguments["error"]["code"] == -32602


def test_stdio_legacy_handshake_then_tool_discovery_and_calls() -> None:
    root = Path(sys.prefix) / "etc" / "pda-sources"
    root.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=root) as folder:
        profile = Path(folder)
        _write_profile(
            profile,
            source="knowledge",
            resource="docs",
            target={
                "endpoint": "knowledge://shared",
                "options": {"collection": "knowledge"},
            },
        )
        hit = _hit()
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "knowledge.search",
                    "arguments": {
                        "resource": "docs",
                        "query": "hi",
                        "_pda_hits": [hit],
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "knowledge.search",
                    "arguments": {
                        "resource": "other",
                        "query": "hi",
                        "_pda_hits": [hit],
                    },
                },
            },
            {"jsonrpc": "2.0", "id": 8, "method": "widgets/list"},
        ]
        result, replies = _run_messages(profile, messages)
        assert "Traceback" not in result.stderr
        assert len(replies) == 8
        (
            not_ready,
            ping,
            init,
            still_not_ready,
            listed,
            called,
            denied,
            widgets,
        ) = replies

        assert not_ready["error"]["code"] == -32600
        assert not_ready["error"]["message"] == "not_initialized"
        assert ping["result"] == {}
        assert init["result"]["protocolVersion"] == "2025-06-18"
        assert init["result"]["serverInfo"] == {
            "name": "pda-source",
            "version": "0.1.0",
        }
        assert still_not_ready["error"]["code"] == -32600
        assert still_not_ready["error"]["message"] == "not_initialized"

        assert listed["result"]["resultType"] == "complete"
        assert listed["result"]["ttlMs"] == 60_000
        assert listed["result"]["cacheScope"] == "private"
        assert [tool["name"] for tool in listed["result"]["tools"]] == [
            "knowledge.search"
        ]

        expected = {
            "source": "knowledge",
            "resource": "docs",
            "data": {"results": [{"id": "doc1", "title": "Guide", "snippet": "Hello"}]},
        }
        assert called["result"]["structuredContent"] == expected
        assert json.loads(called["result"]["content"][0]["text"]) == expected
        assert denied["result"]["isError"] is True
        assert denied["result"]["content"][0]["text"] == "source_scope_denied"
        assert widgets["result"]["widgets"][0]["widget_id"] == "knowledge.result"


def test_stdio_parse_error_returns_null_id_and_continues() -> None:
    root = Path(sys.prefix) / "etc" / "pda-sources"
    root.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=root) as folder:
        profile = Path(folder)
        _write_profile(
            profile,
            source="knowledge",
            resource="docs",
            target={
                "endpoint": "knowledge://shared",
                "options": {"collection": "knowledge"},
            },
        )
        result = _run_lines(
            profile,
            [
                "not-json",
                json.dumps({"jsonrpc": "1.0", "id": 9, "method": "ping"}),
                json.dumps(_latest(1, "server/discover")),
            ],
        )
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        assert len(replies) == 3
        assert replies[0]["id"] is None
        assert replies[0]["error"]["code"] == -32700
        assert replies[1]["id"] == 9
        assert replies[1]["error"]["code"] == -32600
        assert replies[2]["result"]["resultType"] == "complete"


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
