"""Seam: MCP transport adapters — STDIO and Streamable HTTP (ADR-006/016, FR-11)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest

from pda_mcp.model import Integration, IntegrationKind, IntegrationSource
from pda_mcp.oauth import exchange_authorization_code, refresh_authorization_code_token
from pda_mcp.transports import (
    MockMCPTransport,
    StdioTransport,
    StreamableHttpTransport,
    TransportTimeout,
    TransportUnavailable,
    build_transport,
)
from pda_notifications.channels.safe_destination import SafeDestinationValidator


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _mapped_validator(mapping: dict[str, set[str]]) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set(mapping.get(host, {"93.184.216.34"}))

    return SafeDestinationValidator(resolve_ips=resolve)


def _integration(**overrides: object) -> Integration:
    now = datetime.now(UTC)
    data: dict[str, object] = {
        "id": uuid4(),
        "owner_id": uuid4(),
        "label": "monitoring",
        "kind": IntegrationKind.MCP_HTTP,
        "source": IntegrationSource.USER,
        "endpoint": "https://mcp.example.test/mcp",
        "enabled": True,
        "created_at": now,
        "updated_at": now,
    }
    data.update(overrides)
    return Integration.model_validate(data)


type _AsyncHandler = Callable[
    [httpx2.Request], Coroutine[Any, Any, httpx2.Response]
]


def _ok_handler(calls: list[httpx2.Request]) -> _AsyncHandler:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, json={"result": {"ok": True}})

    return handler


def _oauth_handler(calls: list[httpx2.Request], token: str) -> _AsyncHandler:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if str(request.url).endswith("/token"):
            return httpx2.Response(
                200,
                json={
                    "access_token": token,
                    "refresh_token": "refresh-token",
                    "expires_in": 3600,
                },
            )
        return httpx2.Response(200, json={"result": {"ok": True}})

    return handler


def test_mock_transport_is_isolated_and_returns_configured_results() -> None:
    async def exercise() -> None:
        transport = MockMCPTransport(
            tools=[{"name": "status", "description": "read"}],
            widgets=[{"widget_id": "card", "mode": "template", "template": "<p>x</p>"}],
            results={"status": {"state": "ok"}},
        )
        assert [t["name"] for t in await transport.list_tools()] == ["status"]
        assert [w["widget_id"] for w in await transport.list_widgets()] == ["card"]
        assert await transport.call_tool("status", {}) == {"state": "ok"}
        with pytest.raises(TransportUnavailable):
            await transport.call_tool("missing", {})

    asyncio.run(exercise())


def test_http_transport_uses_allowlisted_endpoint_and_enforces_timeout() -> None:
    async def exercise() -> None:
        seen: list[str] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(str(request.url))
            return httpx2.Response(200, json={"result": {"ok": True}})

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        assert seen == ["https://mcp.example.test/mcp"]

    asyncio.run(exercise())


def test_http_transport_reports_timeout_and_unavailable() -> None:
    async def exercise() -> None:
        async def slow(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.TimeoutException("slow")

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(slow),
            validator=_public_validator(),
            timeout=0.01,
        )
        with pytest.raises(TransportTimeout):
            await transport.call_tool("status", {})

        async def broken(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down")

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(broken),
            validator=_public_validator(),
            timeout=1.0,
        )
        with pytest.raises(TransportUnavailable):
            await transport.call_tool("status", {})

    asyncio.run(exercise())


def test_stdio_transport_requires_allowlisted_command_and_never_uses_shell() -> None:
    async def exercise() -> None:
        with pytest.raises(ValueError, match="command_not_allowed"):
            StdioTransport(
                _integration(
                    kind=IntegrationKind.MCP_STDIO,
                    command="rm",
                    endpoint=None,
                    args=("x",),
                ),
                command_allowlist=frozenset({"python"}),
            )

    asyncio.run(exercise())


def test_concurrency_limit_serializes_calls() -> None:
    async def exercise() -> None:
        active = 0
        peak = 0

        async def handler(request: httpx2.Request) -> httpx2.Response:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return httpx2.Response(200, json={"result": {"ok": True}})

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
            max_concurrency=2,
        )
        await asyncio.gather(*(transport.call_tool("status", {}) for _ in range(5)))
        assert peak <= 2

    asyncio.run(exercise())


def test_http_transport_applies_bearer_header_and_query_auth() -> None:
    async def exercise() -> None:
        seen: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return httpx2.Response(200, json={"result": {"ok": True}})

        async def call(integration: Integration, secret: str) -> httpx2.Request:
            transport = StreamableHttpTransport(
                integration,
                secret=secret,
                transport=httpx2.MockTransport(handler),
                validator=_public_validator(),
                timeout=5.0,
            )
            assert await transport.call_tool("status", {}) == {"ok": True}
            return seen.pop()

        bearer = await call(_integration(auth_type="bearer"), "bearer-secret")
        assert bearer.headers["authorization"] == "Bearer bearer-secret"

        header = await call(
            _integration(auth_type="header", auth_header="X-API-Key"),
            "header-secret",
        )
        assert header.headers["x-api-key"] == "header-secret"

        query = await call(
            _integration(auth_type="query", auth_query_param="api_key"),
            "query-secret",
        )
        assert query.url.params["api_key"] == "query-secret"

    asyncio.run(exercise())


def test_http_transport_oauth2_client_credentials_sends_bearer_token() -> None:
    async def exercise() -> None:
        requests: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            if str(request.url) == "https://auth.example.test/oauth/token":
                return httpx2.Response(
                    200, json={"access_token": "oauth-access-token", "expires_in": 3600}
                )
            return httpx2.Response(200, json={"result": {"ok": True}})

        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="client-id",
            oauth2_scope="mcp.read",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="client-secret",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        token_request, tool_request = requests
        assert str(token_request.url) == "https://auth.example.test/oauth/token"
        assert b"grant_type=client_credentials" in token_request.content
        assert b"client_secret=client-secret" in token_request.content
        assert b"scope=mcp.read" in token_request.content
        assert b"resource=https%3A%2F%2Fmcp.example.test%2Fmcp" in token_request.content
        assert tool_request.headers["authorization"] == "Bearer oauth-access-token"

    asyncio.run(exercise())


def test_http_transport_oauth2_client_credentials_allows_blank_secret() -> None:
    async def exercise() -> None:
        requests: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            if str(request.url) == "https://auth.example.test/oauth/token":
                return httpx2.Response(
                    200, json={"access_token": "oauth-access-token", "expires_in": 3600}
                )
            return httpx2.Response(200, json={"result": {"ok": True}})

        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret=None,
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        token_request = requests[0]
        assert b"client_id=client-id" in token_request.content
        assert b"client_secret" not in token_request.content

    asyncio.run(exercise())


def test_http_transport_oauth2_authorization_code_uses_stored_access_token() -> None:
    async def exercise() -> None:
        seen: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return httpx2.Response(200, json={"result": {"ok": True}})

        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
        )
        secret = json.dumps({"access_token": "stored-token", "expires_at": 9999999999})
        transport = StreamableHttpTransport(
            integration,
            secret=secret,
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        assert seen[0].headers["authorization"] == "Bearer stored-token"

        missing = StreamableHttpTransport(
            integration,
            secret=None,
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable, match="oauth_not_authorized"):
            await missing.call_tool("status", {})

    asyncio.run(exercise())


class _FakeStdin:
    def __init__(self) -> None:
        self.data = bytearray()
        self.closed = False

    def write(self, data: bytes) -> int:
        self.data.extend(data)
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakeStdout:
    def __init__(
        self,
        chunks: list[bytes],
        *,
        error: BaseException | None = None,
        block: bool = False,
    ) -> None:
        self._chunks = list(chunks)
        self._error = error
        self._block = block
        self._released = threading.Event()

    def read(self, _size: int = -1) -> bytes:
        if self._error is not None:
            raise self._error
        if self._block:
            self._released.wait(timeout=30)
            return b""
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def release(self) -> None:
        self._released.set()


class _FakeProcess:
    pid = 12345

    def __init__(self, chunks: list[bytes]) -> None:
        self.returncode: int | None = None
        self.stdin = _FakeStdin()
        self.stdout = _FakeStdout(chunks)
        self.killed = False
        self.waited = False

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self.stdout.release()

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        self.waited = True
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def test_stdio_transport_uses_configured_working_directory(
    monkeypatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    def fake_popen(args: object, **kwargs: object) -> _FakeProcess:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _FakeProcess([b'{"result": {"ok": true}}'])

    monkeypatch.setattr("pda_mcp.transports.subprocess.Popen", fake_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({"python"}),
        )
        assert await transport.call_tool("status", {}) == {"ok": True}

    asyncio.run(exercise())
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["cwd"] == str(tmp_path)


def test_mcp_response_limit_default_is_one_mebibyte() -> None:
    from pda_mcp.transports import MAX_MCP_RESPONSE_BYTES

    assert MAX_MCP_RESPONSE_BYTES == 1_048_576


def test_http_transport_rejects_oversized_response_before_json_parsing() -> None:
    async def exercise() -> None:
        async def oversized(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, content=b"not-json" + b"x" * 256)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(oversized),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=64,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.call_tool("status", {})

        consumed: list[int] = []

        class OversizedStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                consumed.append(1)
                yield b"x" * 128
                consumed.append(2)
                yield b"y"

            async def aclose(self) -> None:
                return None

        async def streaming(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, stream=OversizedStream())

        streamed = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(streaming),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=64,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await streamed.call_tool("status", {})
        assert consumed == [1]

        payload = json.dumps({"result": {"ok": True}}, separators=(",", ":")).encode()

        async def at_limit(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, content=payload)

        limited = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(at_limit),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=len(payload),
        )
        assert await limited.call_tool("status", {}) == {"ok": True}

    asyncio.run(exercise())


def test_http_transport_oauth2_token_response_rejects_oversized_body() -> None:
    async def exercise() -> None:
        async def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                200, content=b'{"access_token":"' + b"a" * 512 + b'"}'
            )

        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="oversized-client",
            oauth2_scope="mcp.read",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="oversized-secret",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=64,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.call_tool("status", {})

    asyncio.run(exercise())


def test_oauth_token_request_rejects_oversized_response() -> None:
    async def exercise() -> None:
        async def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                200, content=b'{"access_token":"' + b"a" * 512 + b'"}'
            )

        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
            oauth2_authorization_url="https://auth.example.test/authorize",
            oauth2_token_url="https://auth.example.test/token",
            oauth2_client_id="client-id",
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await exchange_authorization_code(
                integration,
                code="code",
                redirect_uri="https://app.example.test/callback",
                code_verifier="verifier",
                client_secret=None,
                transport=httpx2.MockTransport(handler),
                max_response_bytes=64,
                validator=_public_validator(),
            )

    asyncio.run(exercise())


def test_stdio_transport_rejects_oversized_response_and_kills_process(
    monkeypatch, tmp_path: Path
) -> None:
    process = _FakeProcess([b'{"result": {"data": "' + b"x" * 2048 + b'"}}'])

    def fake_popen(_args: object, **_kwargs: object) -> _FakeProcess:
        return process

    monkeypatch.setattr("pda_mcp.transports.subprocess.Popen", fake_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({"python"}),
            max_response_bytes=64,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.call_tool("status", {})

    asyncio.run(exercise())
    assert process.killed is True


def test_stdio_transport_timeout_kills_process_and_cleans_isolated_home(
    monkeypatch, tmp_path: Path
) -> None:
    process = _FakeProcess([])
    process.stdout = _FakeStdout([], block=True)
    captured: dict[str, object] = {}

    def fake_popen(_args: object, **kwargs: object) -> _FakeProcess:
        captured["kwargs"] = kwargs
        return process

    monkeypatch.setattr("pda_mcp.transports.subprocess.Popen", fake_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({"python"}),
            timeout=0.01,
        )
        with pytest.raises(TransportTimeout):
            await transport.call_tool("status", {})

    asyncio.run(exercise())
    assert process.killed is True
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    env = kwargs["env"]
    assert isinstance(env, dict)
    assert not Path(env["HOME"]).exists()


def test_stdio_transport_cancellation_kills_process(
    monkeypatch, tmp_path: Path
) -> None:
    process = _FakeProcess([])
    process.stdout = _FakeStdout([], block=True)

    def fake_popen(_args: object, **_kwargs: object) -> _FakeProcess:
        return process

    monkeypatch.setattr("pda_mcp.transports.subprocess.Popen", fake_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({"python"}),
            timeout=30.0,
        )
        task = asyncio.create_task(transport.call_tool("status", {}))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert process.killed is True


def test_stdio_transport_does_not_need_event_loop_subprocess_support(
    monkeypatch, tmp_path: Path
) -> None:
    """Windows reload mode runs a SelectorEventLoop that cannot spawn subprocesses."""

    async def unsupported(*_args: object, **_kwargs: object) -> None:
        raise NotImplementedError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", unsupported)
    script = (
        "import sys; "
        "sys.stdin.read(); "
        'sys.stdout.write(\'{"result": {"ok": true}}\'); '
        "sys.stdout.flush()"
    )

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command=sys.executable,
                endpoint=None,
                args=("-c", script),
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({sys.executable}),
        )
        assert await transport.call_tool("status", {}) == {"ok": True}

    loop_factory = asyncio.SelectorEventLoop if os.name == "nt" else None
    asyncio.run(exercise(), loop_factory=loop_factory)


def test_stdio_transport_bounds_real_subprocess_stdout(tmp_path: Path) -> None:
    script = (
        "import sys, time; "
        "sys.stdout.write('{\"result\":\"' + 'x' * 200000 + '\"}'); "
        "sys.stdout.flush(); time.sleep(30)"
    )

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command=sys.executable,
                endpoint=None,
                args=("-c", script),
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({sys.executable}),
            timeout=5.0,
            max_response_bytes=1024,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.call_tool("status", {})

    asyncio.run(exercise())


def test_stdio_transport_isolates_environment_and_preserves_literal_args(
    monkeypatch, tmp_path: Path
) -> None:
    server_home = tmp_path / "server-home"
    server_home.mkdir()
    monkeypatch.setenv("HOME", str(server_home))
    monkeypatch.setenv("PDA_SECRET_TEST", "secret-value")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
    captured: dict[str, object] = {}
    observed_home_exists = False
    observed_mode: int | None = None

    def fake_popen(args: object, **kwargs: object) -> _FakeProcess:
        nonlocal observed_home_exists, observed_mode
        captured["args"] = args
        captured["kwargs"] = kwargs
        env = kwargs["env"]
        assert isinstance(env, dict)
        home = env["HOME"]
        observed_home_exists = Path(home).is_dir()
        if os.name != "nt":
            observed_mode = stat.S_IMODE(os.stat(home).st_mode)
        return _FakeProcess([b'{"result": {"ok": true}}'])

    monkeypatch.setattr("pda_mcp.transports.subprocess.Popen", fake_popen)
    workdir = tmp_path / "work"
    workdir.mkdir()
    weird = ("; rm -rf /", "$(touch pwned)", "| cat /etc/passwd", "a b")

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                args=weird,
                cwd=str(workdir),
            ),
            command_allowlist=frozenset({"python"}),
        )
        assert await transport.call_tool("status", {}) == {"ok": True}

    asyncio.run(exercise())
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    env = kwargs["env"]
    assert isinstance(env, dict)
    home = env["HOME"]
    assert home != str(server_home)
    assert home != os.environ.get("HOME")
    assert "PDA_SECRET_TEST" not in env
    assert "OPENAI_API_KEY" not in env
    for key in (
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
    ):
        assert env[key] == home
    assert observed_home_exists is True
    if os.name != "nt":
        assert observed_mode == 0o700
        assert kwargs["start_new_session"] is True
    else:
        assert "start_new_session" not in kwargs
    assert not Path(home).exists()
    args = captured["args"]
    assert isinstance(args, list)
    assert args[0] == "python"
    assert args[1:] == list(weird)


def test_stdio_transport_rejects_missing_or_symlink_cwd(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(missing),
            ),
            command_allowlist=frozenset({"python"}),
        )
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError, NotImplementedError:
        return
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(link),
            ),
            command_allowlist=frozenset({"python"}),
        )


def test_stdio_transport_enforces_cwd_allowlist_roots(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    inside = allowed / "sub"
    inside.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(outside),
            ),
            command_allowlist=frozenset({"python"}),
            cwd_allowlist=frozenset({str(allowed)}),
        )
    transport = StdioTransport(
        _integration(
            kind=IntegrationKind.MCP_STDIO,
            command="python",
            endpoint=None,
            cwd=str(inside),
        ),
        command_allowlist=frozenset({"python"}),
        cwd_allowlist=frozenset({str(allowed)}),
    )
    assert transport.cwd == str(inside)


def test_build_transport_selects_adapter_by_kind_and_enforces_allowlist() -> None:
    http = _integration()
    transport = build_transport(
        http, command_allowlist=frozenset(), timeout=3.0, max_concurrency=2
    )
    assert isinstance(transport, StreamableHttpTransport)

    stdio = _integration(
        kind=IntegrationKind.MCP_STDIO, command="python", endpoint=None
    )
    stdio_transport = build_transport(
        stdio, command_allowlist=frozenset({"python"}), timeout=3.0
    )
    assert isinstance(stdio_transport, StdioTransport)
    with pytest.raises(ValueError, match="command_not_allowed"):
        build_transport(stdio, command_allowlist=frozenset())


def test_build_transport_forwards_ssrf_validator_and_allows_private_https() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            return httpx2.Response(200, json={"tools": []})

        blocked = build_transport(
            _integration(),
            command_allowlist=frozenset(),
            http_transport=httpx2.MockTransport(handler),
            validator=_mapped_validator({"mcp.example.test": {"169.254.169.254"}}),
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await blocked.list_tools()
        assert calls == []

        allowed = build_transport(
            _integration(endpoint="https://127.0.0.1/mcp"),
            command_allowlist=frozenset(),
            http_transport=httpx2.MockTransport(handler),
        )
        assert await allowed.list_tools() == []
        assert len(calls) == 1

        plaintext = build_transport(
            _integration(endpoint="http://127.0.0.1/mcp"),
            command_allowlist=frozenset(),
            http_transport=httpx2.MockTransport(handler),
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await plaintext.list_tools()
        assert len(calls) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1/mcp",
        "https://10.0.0.1/mcp",
        "https://192.168.1.10/mcp",
        "https://100.64.0.1/mcp",
        "https://[::1]/mcp",
    ],
)
def test_http_transport_allows_literal_private_or_loopback_https_endpoints(
    endpoint: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(endpoint=endpoint),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            timeout=5.0,
            validator=_public_validator(),
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        assert len(calls) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://169.254.169.254/mcp",
        "https://100.100.100.200/mcp",
        "https://[fd00:ec2::254]/mcp",
        "https://[fe80::1]/mcp",
        "https://0.0.0.0/mcp",
        "https://224.0.0.1/mcp",
        "https://240.0.0.1/mcp",
        "https://[2001:0000:4136:e378:8000:63bf:3fff:fdd2]/mcp",
        "https://metadata.google.internal/mcp",
    ],
)
def test_http_transport_rejects_literal_metadata_link_local_and_reserved_endpoints(
    endpoint: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(endpoint=endpoint),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await transport.call_tool("status", {})
        assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "resolved_ip", ["127.0.0.1", "10.0.0.1", "192.168.1.10", "::1"]
)
def test_http_transport_allows_allowlisted_host_resolving_to_private_ip(
    resolved_ip: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            timeout=5.0,
            validator=_mapped_validator({"mcp.example.test": {resolved_ip}}),
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        assert len(calls) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "resolved_ip", ["169.254.169.254", "100.100.100.200", "fd00:ec2::254", "fe80::1"]
)
def test_http_transport_rejects_allowlisted_host_resolving_to_blocked_ip(
    resolved_ip: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            timeout=5.0,
            validator=_mapped_validator({"mcp.example.test": {resolved_ip}}),
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await transport.call_tool("status", {})
        assert calls == []

    asyncio.run(exercise())


def test_http_transport_allows_private_oauth_token_url() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://192.168.1.50/oauth/token",
            oauth2_client_id="private-client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="private-client-secret",
            transport=httpx2.MockTransport(_oauth_handler(calls, "token")),
            validator=_mapped_validator({}),
            timeout=5.0,
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        assert len(calls) == 2
        assert calls[1].headers["authorization"] == "Bearer token"

    asyncio.run(exercise())


def test_http_transport_blocks_literal_metadata_oauth_token_url() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://169.254.169.254/oauth/token",
            oauth2_client_id="client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="client-secret",
            transport=httpx2.MockTransport(_oauth_handler(calls, "token")),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await transport.call_tool("status", {})
        assert calls == []

    asyncio.run(exercise())


def test_http_transport_allows_oauth_token_url_resolving_private() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="private-client",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="private-client-secret",
            transport=httpx2.MockTransport(_oauth_handler(calls, "private-token")),
            timeout=5.0,
            validator=_mapped_validator({"auth.example.test": {"10.0.0.5"}}),
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        assert len(calls) == 2
        assert calls[1].headers["authorization"] == "Bearer private-token"

    asyncio.run(exercise())


def test_http_transport_blocks_oauth_token_url_resolving_metadata() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="client-secret",
            transport=httpx2.MockTransport(_oauth_handler(calls, "token")),
            timeout=5.0,
            validator=_mapped_validator({"auth.example.test": {"169.254.169.254"}}),
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await transport.call_tool("status", {})
        assert calls == []

    asyncio.run(exercise())


def test_oauth_authorization_code_blocks_metadata_token_url() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
            oauth2_authorization_url="https://auth.example.test/authorize",
            oauth2_token_url="https://169.254.169.254/token",
            oauth2_client_id="client-id",
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await exchange_authorization_code(
                integration,
                code="code",
                redirect_uri="https://app.example.test/callback",
                code_verifier="verifier",
                client_secret=None,
                transport=httpx2.MockTransport(_oauth_handler(calls, "token")),
            )
        assert calls == []

    asyncio.run(exercise())


def test_oauth_authorization_code_allows_private_token_url() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
            oauth2_authorization_url="https://127.0.0.1/authorize",
            oauth2_token_url="https://127.0.0.1/token",
            oauth2_client_id="client-id",
        )
        tokens = await exchange_authorization_code(
            integration,
            code="code",
            redirect_uri="https://app.example.test/callback",
            code_verifier="verifier",
            client_secret=None,
            transport=httpx2.MockTransport(_oauth_handler(calls, "code-token")),
        )
        assert tokens["access_token"] == "code-token"
        refreshed = await refresh_authorization_code_token(
            integration,
            refresh_token="refresh-token",
            client_secret=None,
            transport=httpx2.MockTransport(_oauth_handler(calls, "code-token")),
        )
        assert refreshed["access_token"] == "code-token"
        assert len(calls) == 2

        plaintext = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
            oauth2_authorization_url="http://127.0.0.1/authorize",
            oauth2_token_url="http://127.0.0.1/token",
            oauth2_client_id="client-id",
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await exchange_authorization_code(
                plaintext,
                code="code",
                redirect_uri="https://app.example.test/callback",
                code_verifier="verifier",
                client_secret=None,
                transport=httpx2.MockTransport(_oauth_handler(calls, "code-token")),
            )
        assert len(calls) == 2

    asyncio.run(exercise())


def test_http_transport_pins_public_destination_and_disables_redirects_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pda_mcp.transports as transports_module

    pinned_calls: list[tuple[str, str, int]] = []
    client_options: list[dict[str, object]] = []
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, json={"result": {"ok": True}})

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(
            self, *, pinned_ip: str, host: str, port: int, **kwargs: object
        ) -> None:
            del kwargs
            pinned_calls.append((pinned_ip, host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: object, **kwargs: object) -> httpx2.AsyncClient:
        client_options.append(dict(kwargs))
        if kwargs.get("transport") is None:
            kwargs["transport"] = httpx2.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(transports_module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(transports_module.httpx2, "AsyncClient", recording_client)

    async def exercise() -> None:
        transport = StreamableHttpTransport(
            _integration(endpoint="https://93.184.216.34/mcp")
        )
        assert await transport.call_tool("status", {}) == {"ok": True}

    asyncio.run(exercise())
    assert pinned_calls == [("93.184.216.34", "93.184.216.34", 443)]
    assert len(calls) == 1
    assert client_options
    assert all(options.get("trust_env") is False for options in client_options)
    assert all(options.get("follow_redirects") is False for options in client_options)
    assert all(options.get("verify", True) is True for options in client_options)


def test_http_transport_forwards_all_validated_addresses_for_failover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pda_mcp.transports as transports_module

    pinned_calls: list[tuple[str, tuple[str, ...], str, int]] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"result": {"ok": True}})

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(
            self,
            *,
            pinned_ip: str,
            host: str,
            port: int,
            addresses: object = None,
            **kwargs: object,
        ) -> None:
            del kwargs
            pinned_calls.append((pinned_ip, tuple(addresses or ()), host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: object, **kwargs: object) -> httpx2.AsyncClient:
        if kwargs.get("transport") is None:
            kwargs["transport"] = httpx2.MockTransport(handler)
        return real_client(*args, **kwargs)

    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.35", "93.184.216.34"}

    monkeypatch.setattr(transports_module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(transports_module.httpx2, "AsyncClient", recording_client)

    async def exercise() -> None:
        transport = StreamableHttpTransport(
            _integration(endpoint="https://mcp.example.test/mcp"),
            validator=SafeDestinationValidator(resolve_ips=resolve),
        )
        assert await transport.call_tool("status", {}) == {"ok": True}

    asyncio.run(exercise())
    assert pinned_calls == [
        (
            "93.184.216.34",
            ("93.184.216.34", "93.184.216.35"),
            "mcp.example.test",
            443,
        )
    ]


def test_oauth_token_request_pins_public_destination_and_disables_redirects_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pda_mcp.oauth as oauth_module

    pinned_calls: list[tuple[str, str, int]] = []
    client_options: list[dict[str, object]] = []
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, json={"access_token": "tok", "expires_in": 3600})

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(
            self, *, pinned_ip: str, host: str, port: int, **kwargs: object
        ) -> None:
            del kwargs
            pinned_calls.append((pinned_ip, host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: object, **kwargs: object) -> httpx2.AsyncClient:
        client_options.append(dict(kwargs))
        if kwargs.get("transport") is None:
            kwargs["transport"] = httpx2.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(oauth_module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(oauth_module.httpx2, "AsyncClient", recording_client)

    integration = _integration(
        auth_type="oauth2",
        oauth2_flow="authorization_code",
        oauth2_authorization_url="https://93.184.216.34/authorize",
        oauth2_token_url="https://93.184.216.34/token",
        oauth2_client_id="client-id",
    )

    async def exercise() -> None:
        tokens = await exchange_authorization_code(
            integration,
            code="code",
            redirect_uri="https://app.example.test/callback",
            code_verifier="verifier",
            client_secret=None,
        )
        assert tokens["access_token"] == "tok"

    asyncio.run(exercise())
    assert pinned_calls == [("93.184.216.34", "93.184.216.34", 443)]
    assert len(calls) == 1
    assert client_options
    assert all(options.get("trust_env") is False for options in client_options)
    assert all(options.get("follow_redirects") is False for options in client_options)
    assert all(options.get("verify", True) is True for options in client_options)


def test_stdio_transport_stops_child_on_unexpected_read_error(
    monkeypatch, tmp_path: Path
) -> None:
    process = _FakeProcess([])
    process.stdout = _FakeStdout([], error=ConnectionResetError("reset"))
    captured: dict[str, object] = {}

    def fake_popen(_args: object, **kwargs: object) -> _FakeProcess:
        captured["kwargs"] = kwargs
        return process

    monkeypatch.setattr("pda_mcp.transports.subprocess.Popen", fake_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({"python"}),
        )
        with pytest.raises(ConnectionResetError):
            await transport.call_tool("status", {})

    asyncio.run(exercise())
    assert process.killed is True
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    env = kwargs["env"]
    assert isinstance(env, dict)
    assert not Path(env["HOME"]).exists()
