"""Seam: mail MCP process startup over STDIO and Streamable HTTP (ADR-021)."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport as FastMCPStdioTransport
from sqlalchemy import insert, select

import pda_mcp.stdio as stdio_module
from pda_api.mail_mcp import MailMCPStdioSpec, build_mail_mcp_stdio_spec
from pda_mail.client import MailService
from pda_mail.model import (
    MailAccess,
    MailAccountCreateRecord,
    MailEndpointCreate,
)
from pda_mail.service import MailAccountService
from pda_mail_mcp import MailMCPDependencies, create_mail_server
from pda_mcp.model import Integration, IntegrationKind
from pda_mcp.protocol import (
    PROTOCOL_VERSION_LEGACY,
    MCPToolCallOutcome,
)
from pda_mcp.transports import (
    StdioTransport,
    StreamableHttpTransport,
    TransportTimeout,
    TransportUnavailable,
    reset_stdio_processes,
    reset_transport_caches,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig, ensure_key_ring
from pda_persistence.install_config import (
    InstallConfig,
    write_install_config,
)
from pda_persistence.mail import PostgresMailStore
from pda_persistence.schema import owner
from pda_persistence.settings import ChatCipher

ROOT = Path(__file__).resolve().parent.parent
IMAP_SECRET = "imap-mcp-plaintext-secret"
SMTP_SECRET = "smtp-mcp-plaintext-secret"
ACCOUNT_A_IMAP_USERNAME = "reader-a@example.test"
ACCOUNT_A_IMAP_SECRET = "imap-a-mcp-plaintext-secret"
ACCOUNT_A_SMTP_USERNAME = "sender-a@example.test"
ACCOUNT_A_SMTP_SECRET = "smtp-a-mcp-plaintext-secret"
ACCOUNT_B_IMAP_USERNAME = "reader-b@example.test"
ACCOUNT_B_IMAP_SECRET = "imap-b-mcp-plaintext-secret"
ACCOUNT_B_SMTP_USERNAME = "sender-b@example.test"
ACCOUNT_B_SMTP_SECRET = "smtp-b-mcp-plaintext-secret"


@pytest.fixture(autouse=True)
def _reset_pda_mcp_transport_caches():
    reset_transport_caches()
    yield
    reset_transport_caches()


def _raw_message(
    *,
    subject: str = "Quarterly report",
    body: str = "Hello body text with details",
) -> bytes:
    message = EmailMessage()
    message["From"] = "Sender <sender@example.test>"
    message["To"] = "ops@example.test"
    message["Subject"] = subject
    message["Date"] = "Fri, 25 Dec 2026 10:00:00 +0000"
    message.set_content(body)
    return message.as_bytes()


class FakeImapServer:
    """Minimal local IMAP4rev1 server so real mail MCP processes can fetch."""

    def __init__(self, *, messages: dict[int, bytes]) -> None:
        self.messages = messages
        self.commands: list[str] = []
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._handlers: set[asyncio.Task[None]] = set()

    async def start(self) -> FakeImapServer:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def aclose(self) -> None:
        if self._server is not None:
            self._server.close()
        for writer in list(self._writers):
            writer.close()
        for task in list(self._handlers):
            task.cancel()
        if self._handlers:
            await asyncio.gather(*self._handlers, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._handlers.add(task)
        self._writers.add(writer)
        try:
            writer.write(b"* OK fake ready\r\n")
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                self.commands.append(text)
                tag, _, command = text.partition(" ")
                upper = command.upper()
                if upper.startswith("CAPABILITY"):
                    writer.write(b"* CAPABILITY IMAP4rev1\r\n")
                    writer.write(f"{tag} OK CAPABILITY completed\r\n".encode())
                elif upper.startswith("LOGIN"):
                    writer.write(f"{tag} OK LOGIN completed\r\n".encode())
                elif upper.startswith(("SELECT", "EXAMINE")):
                    writer.write(b"* 1 EXISTS\r\n")
                    writer.write(f"{tag} OK SELECT completed\r\n".encode())
                elif upper.startswith("UID SEARCH"):
                    uids = " ".join(str(uid) for uid in sorted(self.messages))
                    writer.write(f"* SEARCH {uids}\r\n".encode())
                    writer.write(f"{tag} OK SEARCH completed\r\n".encode())
                elif upper.startswith("UID FETCH"):
                    match = re.search(r"UID FETCH (\d+)", command, re.IGNORECASE)
                    uid = int(match.group(1)) if match else 0
                    data = self.messages.get(uid, b"")
                    writer.write(
                        f"* {uid} FETCH (UID {uid} BODY[] {{{len(data)}}}\r\n".encode()
                    )
                    writer.write(data)
                    writer.write(b")\r\n")
                    writer.write(f"{tag} OK FETCH completed\r\n".encode())
                elif upper.startswith("UID STORE"):
                    match = re.search(r"UID STORE (\d+)", command, re.IGNORECASE)
                    uid = int(match.group(1)) if match else 0
                    writer.write(
                        f"* {uid} FETCH (UID {uid} FLAGS (\\Seen))\r\n".encode()
                    )
                    writer.write(f"{tag} OK STORE completed\r\n".encode())
                elif upper.startswith("LOGOUT"):
                    writer.write(f"* BYE\r\n{tag} OK LOGOUT completed\r\n".encode())
                    await writer.drain()
                    break
                else:
                    writer.write(f"{tag} BAD unknown\r\n".encode())
                await writer.drain()
        except ConnectionError, asyncio.CancelledError:
            pass
        finally:
            self._writers.discard(writer)
            self._handlers.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001, S110 - best-effort cleanup
                pass


def test_workspace_registers_mail_mcp_package() -> None:
    import tomllib

    root = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert root["project"]["dependencies"].count("pda-mail-mcp") == 1
    assert root["tool"]["uv"]["sources"]["pda-mail-mcp"] == {"workspace": True}
    assert "packages/mail-mcp" in root["tool"]["uv"]["workspace"]["members"]
    assert (
        "packages/mail-mcp/src" in root["tool"]["pytest"]["ini_options"]["pythonpath"]
    )
    assert "packages/mail-mcp/src" in root["tool"]["ruff"]["src"]
    assert "packages/mail-mcp/src" in root["tool"]["ty"]["environment"]["root"]
    package = tomllib.loads(
        (ROOT / "packages" / "mail-mcp" / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert "fastmcp>=4.2.11,<5" in package["project"]["dependencies"]
    assert package["tool"]["uv"]["sources"]["pda-mail"] == {"workspace": True}
    assert package["tool"]["uv"]["sources"]["pda-persistence"] == {"workspace": True}


def _server_config(dsn: str, key_path: Path) -> ServerEnvConfig:
    parts = urlsplit(dsn)
    sslmode = parse_qs(parts.query).get("sslmode", [None])[0]
    return ServerEnvConfig.model_validate(
        {
            "postgres_host": parts.hostname,
            "postgres_port": parts.port or 5432,
            "postgres_database": parts.path.lstrip("/") or "postgres",
            "postgres_username": parts.username or "postgres",
            "postgres_password": parts.password,
            "postgres_sslmode": sslmode,
            "chat_keys_ref": key_path,
            "active_key_version": 1,
        }
    )


async def _create_mail_account(
    store: PostgresMailStore,
    owner_id: UUID,
    *,
    label: str,
    imap_host: str = "imap.example.test",
    imap_port: int = 993,
    imap_tls: bool = True,
    imap_username: str = "reader@example.test",
    imap_password: str = IMAP_SECRET,
    smtp_username: str = "sender@example.test",
    smtp_password: str = SMTP_SECRET,
) -> UUID:
    account = await store.create_account(
        owner_id,
        MailAccountCreateRecord(
            label=label,
            mode="smtp_imap",
            enabled=True,
            access=MailAccess(read=True, write=False),
            smtp=MailEndpointCreate(
                host="smtp.example.test",
                port=587,
                tls=True,
                username=smtp_username,
                password=smtp_password,
            ),
            imap=MailEndpointCreate(
                host=imap_host,
                port=imap_port,
                tls=imap_tls,
                username=imap_username,
                password=imap_password,
            ),
        ),
    )
    return account.id


async def _seed(
    dsn: str,
    cipher,
    *,
    imap_host: str = "imap.example.test",
    imap_port: int = 993,
    imap_tls: bool = True,
) -> UUID:
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        owner_id = uuid4()
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresMailStore(sessions, cipher)
        return await _create_mail_account(
            store,
            owner_id,
            label="work",
            imap_host=imap_host,
            imap_port=imap_port,
            imap_tls=imap_tls,
        )
    finally:
        await engine.dispose()


async def _prepare_scoped_async(
    postgres_dsn: str, tmp_path: Path
) -> tuple[Path, UUID, UUID]:
    await apply_migrations(postgres_dsn, ROOT / "migrations")
    cipher = ensure_key_ring(tmp_path / "chat-keys.json", 1)
    engine = create_engine(
        postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
    )
    sessions = create_sessionmaker(engine)
    try:
        owner_id = uuid4()
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresMailStore(sessions, cipher)
        account_a = await _create_mail_account(
            store,
            owner_id,
            label="work",
            imap_username=ACCOUNT_A_IMAP_USERNAME,
            imap_password=ACCOUNT_A_IMAP_SECRET,
            smtp_username=ACCOUNT_A_SMTP_USERNAME,
            smtp_password=ACCOUNT_A_SMTP_SECRET,
        )
        account_b = await _create_mail_account(
            store,
            owner_id,
            label="personal",
            imap_username=ACCOUNT_B_IMAP_USERNAME,
            imap_password=ACCOUNT_B_IMAP_SECRET,
            smtp_username=ACCOUNT_B_SMTP_USERNAME,
            smtp_password=ACCOUNT_B_SMTP_SECRET,
        )
    finally:
        await engine.dispose()
    config = InstallConfig(
        schema_version=1,
        server=_server_config(postgres_dsn, tmp_path / "chat-keys.json"),
    )
    config_path = tmp_path / "config.yaml"
    write_install_config(config_path, config)
    return config_path, account_a, account_b


async def _prepare_async(
    postgres_dsn: str,
    tmp_path: Path,
    *,
    imap_host: str = "imap.example.test",
    imap_port: int = 993,
    imap_tls: bool = True,
) -> tuple[Path, UUID, ChatCipher]:
    await apply_migrations(postgres_dsn, ROOT / "migrations")
    cipher = ensure_key_ring(tmp_path / "chat-keys.json", 1)
    account_id = await _seed(
        postgres_dsn,
        cipher,
        imap_host=imap_host,
        imap_port=imap_port,
        imap_tls=imap_tls,
    )
    config = InstallConfig(
        schema_version=1,
        server=_server_config(postgres_dsn, tmp_path / "chat-keys.json"),
    )
    config_path = tmp_path / "config.yaml"
    write_install_config(config_path, config)
    return config_path, account_id, cipher


def _prepare(postgres_dsn: str, tmp_path: Path) -> tuple[Path, UUID]:
    config_path, account_id, _cipher = asyncio.run(
        _prepare_async(postgres_dsn, tmp_path)
    )
    return config_path, account_id


def _assert_tool_schemas(tools) -> None:
    assert {tool["name"] for tool in tools} == {
        "mail_list_accounts",
        "mail_search",
        "mail_get",
        "mail_mark_read",
        "mail_send",
    }
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"
        assert tool["outputSchema"]["type"] == "object"
    search = next(tool for tool in tools if tool["name"] == "mail_search")
    assert set(search["inputSchema"]["properties"]) == {
        "account_id",
        "folder",
        "query",
        "since",
        "before",
        "limit",
        "mark_read",
    }
    get_tool = next(tool for tool in tools if tool["name"] == "mail_get")
    assert set(get_tool["inputSchema"]["properties"]) == {
        "account_id",
        "folder",
        "uid",
        "mark_read",
    }
    mark_read = next(
        tool for tool in tools if tool["name"] == "mail_mark_read"
    )
    assert set(mark_read["inputSchema"]["properties"]) == {
        "account_id",
        "folder",
        "uid",
    }
    send = next(tool for tool in tools if tool["name"] == "mail_send")
    assert set(send["inputSchema"]["properties"]) == {
        "account_id",
        "to",
        "cc",
        "bcc",
        "subject",
        "body",
    }
    assert send["inputSchema"]["required"] == ["account_id", "to"]


def _assert_accounts(
    structured_content: dict[str, object],
    account_id: UUID,
    *,
    imap_host: str = "imap.example.test",
) -> None:
    assert structured_content["accounts"] == [
        {
            "id": str(account_id),
            "label": "work",
            "mode": "smtp_imap",
            "enabled": True,
            "access": {"read": True, "write": False},
        }
    ]
    encoded = json.dumps(structured_content)
    for secret in (IMAP_SECRET, SMTP_SECRET, imap_host, "smtp.example.test"):
        assert secret not in encoded


def _assert_no_secrets(text: str, *, imap_host: str) -> None:
    for secret in (IMAP_SECRET, SMTP_SECRET, imap_host, "smtp.example.test"):
        assert secret not in text


def _assert_success_outcome(
    outcome: object, *, imap_host: str
) -> MCPToolCallOutcome:
    assert isinstance(outcome, MCPToolCallOutcome)
    assert outcome.is_error is False
    assert outcome.has_structured_content is True
    assert isinstance(outcome.structured_content, dict)
    assert outcome.content
    texts = [
        block["text"]
        for block in outcome.content
        if block.get("type") == "text" and isinstance(block.get("text"), str)
    ]
    assert texts
    assert json.loads(texts[0]) == outcome.structured_content
    _assert_no_secrets(json.dumps(outcome.structured_content), imap_host=imap_host)
    _assert_no_secrets(json.dumps(outcome.content), imap_host=imap_host)
    return outcome


def _assert_error_outcome(outcome: object, code: str) -> None:
    assert isinstance(outcome, MCPToolCallOutcome)
    assert outcome.is_error is True
    assert outcome.has_structured_content is False
    assert outcome.structured_content is None
    texts = [
        block["text"]
        for block in outcome.content
        if block.get("type") == "text" and isinstance(block.get("text"), str)
    ]
    assert texts == [code]


def _assert_tools_and_accounts(tools, result, account_id: UUID) -> None:
    assert {tool.name for tool in tools} == {
        "mail_list_accounts",
        "mail_search",
        "mail_get",
        "mail_mark_read",
        "mail_send",
    }
    for tool in tools:
        assert tool.input_schema["type"] == "object"
        assert tool.output_schema["type"] == "object"
    search = next(tool for tool in tools if tool.name == "mail_search")
    assert set(search.input_schema["properties"]) == {
        "account_id",
        "folder",
        "query",
        "since",
        "before",
        "limit",
        "mark_read",
    }
    get_tool = next(tool for tool in tools if tool.name == "mail_get")
    assert set(get_tool.input_schema["properties"]) == {
        "account_id",
        "folder",
        "uid",
        "mark_read",
    }
    mark_read = next(tool for tool in tools if tool.name == "mail_mark_read")
    assert set(mark_read.input_schema["properties"]) == {
        "account_id",
        "folder",
        "uid",
    }
    send = next(tool for tool in tools if tool.name == "mail_send")
    assert set(send.input_schema["properties"]) == {
        "account_id",
        "to",
        "cc",
        "bcc",
        "subject",
        "body",
    }
    assert send.input_schema["required"] == ["account_id", "to"]
    accounts = result.structured_content["accounts"]
    assert accounts == [
        {
            "id": str(account_id),
            "label": "work",
            "mode": "smtp_imap",
            "enabled": True,
            "access": {"read": True, "write": False},
        }
    ]
    encoded = json.dumps(result.structured_content)
    for secret in (IMAP_SECRET, SMTP_SECRET, "imap.example.test", "smtp.example.test"):
        assert secret not in encoded


def test_stdio_transport_exposes_tool_schemas_and_accounts(
    postgres_dsn: str, tmp_path: Path
) -> None:
    config_path, account_id = _prepare(postgres_dsn, tmp_path)
    log_path = tmp_path / "stdio.log"

    async def exercise() -> None:
        transport = FastMCPStdioTransport(
            command=sys.executable,
            args=[
                "-m",
                "pda_mail_mcp",
                "--transport",
                "stdio",
                "--config",
                str(config_path),
            ],
            cwd=str(ROOT),
            keep_alive=False,
            log_file=log_path,
        )
        async with Client(transport) as client:
            tools = await client.list_tools()
            result = await client.call_tool("mail_list_accounts", {})
            _assert_tools_and_accounts(tools, result, account_id)

    asyncio.run(exercise())
    log = (
        log_path.read_text(encoding="utf-8", errors="replace")
        if log_path.exists()
        else ""
    )
    for secret in (IMAP_SECRET, SMTP_SECRET):
        assert secret not in log


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_http_transport_exposes_tool_schemas_and_accounts(
    postgres_dsn: str, tmp_path: Path
) -> None:
    config_path, account_id = _prepare(postgres_dsn, tmp_path)
    port = _free_port()
    log_path = tmp_path / "http.log"

    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "pda_mail_mcp",
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--config",
                str(config_path),
            ],
            cwd=ROOT,
            stdout=log,
            stderr=log,
        )
        try:

            async def exercise() -> None:
                deadline = time.monotonic() + 20
                last_error: Exception | None = None
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise AssertionError(
                            f"mail MCP HTTP server exited with {process.returncode}"
                        )
                    try:
                        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
                            tools = await client.list_tools()
                            result = await client.call_tool("mail_list_accounts", {})
                            _assert_tools_and_accounts(tools, result, account_id)
                            return
                    except Exception as exc:  # noqa: BLE001 - server may still be binding
                        last_error = exc
                        await asyncio.sleep(0.2)
                raise AssertionError(
                    f"mail MCP HTTP server did not start: {last_error}"
                )

            asyncio.run(exercise())
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    for secret in (IMAP_SECRET, SMTP_SECRET):
        assert secret not in log_text


def _stdio_integration(config_path: Path) -> Integration:
    now = datetime.now(UTC)
    return Integration(
        id=uuid4(),
        owner_id=uuid4(),
        label="mail",
        kind=IntegrationKind.MCP_STDIO,
        command=sys.executable,
        args=(
            "-m",
            "pda_mail_mcp",
            "--transport",
            "stdio",
            "--config",
            str(config_path),
        ),
        cwd=str(ROOT),
        enabled=True,
        created_at=now,
        updated_at=now,
    )


def _http_integration() -> Integration:
    now = datetime.now(UTC)
    return Integration(
        id=uuid4(),
        owner_id=uuid4(),
        label="mail",
        kind=IntegrationKind.MCP_HTTP,
        endpoint="https://127.0.0.1/mcp",
        enabled=True,
        created_at=now,
        updated_at=now,
    )


async def _postgres_mail_dependencies(
    postgres_dsn: str, cipher: ChatCipher
) -> tuple[MailMCPDependencies, Any]:
    engine = create_engine(
        postgres_dsn, pool_size=2, pool_timeout=5.0, command_timeout=5.0
    )
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session:
            owner_id = (
                await session.execute(select(owner.c.id).limit(1))
            ).scalar_one()
        store = PostgresMailStore(sessions, cipher)
        deps = MailMCPDependencies(
            owner_id=owner_id,
            accounts=MailAccountService(store),
            mail=MailService(store),
        )
        return deps, engine
    except BaseException:
        await engine.dispose()
        raise


class _InterceptApp:
    """ASGI seam that intercepts selected JSON-RPC methods before FastMCP."""

    def __init__(
        self,
        inner: Any,
        intercept: Callable[[dict[str, object]], tuple[int, bytes] | None],
    ) -> None:
        self.inner = inner
        self.intercept = intercept

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        chunks: list[bytes] = []
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunks.append(message.get("body", b""))
            more = message.get("more_body", False)
        body = b"".join(chunks)
        payload: dict[str, object] | None = None
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed
        decision = self.intercept(payload) if payload is not None else None
        if decision is not None:
            status, response_body = decision
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send(
                {"type": "http.response.body", "body": response_body}
            )
            return
        delivered = False

        async def replay_receive() -> dict[str, object]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {
                    "type": "http.request",
                    "body": body,
                    "more_body": False,
                }
            return await receive()

        await self.inner(scope, replay_receive, send)


def test_stdio_pda_mcp_transport_latest_discover_list_and_calls(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def exercise() -> None:
        imap = FakeImapServer(messages={7: _raw_message()})
        await imap.start()
        try:
            config_path, account_id, _cipher = await _prepare_async(
                postgres_dsn,
                tmp_path,
                imap_host="127.0.0.1",
                imap_port=imap.port,
                imap_tls=False,
            )
            transport = StdioTransport(
                _stdio_integration(config_path),
                command_allowlist=frozenset({sys.executable}),
                cwd_allowlist=frozenset({str(ROOT)}),
                timeout=30.0,
            )
            try:
                tools = await transport.list_tools()
                _assert_tool_schemas(tools)

                accounts = await transport.call_tool("mail_list_accounts", {})
                success = _assert_success_outcome(
                    accounts, imap_host="127.0.0.1"
                )
                _assert_accounts(
                    success.structured_content,
                    account_id,
                    imap_host="127.0.0.1",
                )

                search = await transport.call_tool(
                    "mail_search",
                    {
                        "account_id": str(account_id),
                        "query": "hello",
                        "limit": 5,
                    },
                )
                search_data = _assert_success_outcome(
                    search, imap_host="127.0.0.1"
                ).structured_content
                assert search_data["account_id"] == str(account_id)
                assert search_data["folder"] == "INBOX"
                assert search_data["untrusted_data"] is True
                assert search_data["messages"][0]["uid"] == 7
                assert search_data["messages"][0]["subject"] == "Quarterly report"

                message = await transport.call_tool(
                    "mail_get",
                    {"account_id": str(account_id), "uid": 7},
                )
                message_data = _assert_success_outcome(
                    message, imap_host="127.0.0.1"
                ).structured_content
                assert message_data["account_id"] == str(account_id)
                assert message_data["untrusted_data"] is True
                assert message_data["message"]["uid"] == 7
                assert (
                    message_data["message"]["body_text"]
                    == "Hello body text with details"
                )
                assert not any(
                    "UID STORE" in command.upper()
                    for command in imap.commands
                )

                invalid = await transport.call_tool(
                    "mail_search",
                    {"account_id": str(account_id), "limit": 0},
                )
                _assert_error_outcome(invalid, "invalid_arguments")

                denied = await transport.call_tool(
                    "mail_send",
                    {
                        "account_id": str(account_id),
                        "to": ["ops@example.test"],
                        "subject": "Hello",
                        "body": "Body",
                    },
                )
                _assert_error_outcome(
                    denied, "mail_policy_write_not_allowed"
                )

                missing = await transport.call_tool(
                    "mail_get",
                    {"account_id": str(uuid4()), "uid": 7},
                )
                _assert_error_outcome(
                    missing, "mail_account_access_denied"
                )

                unknown = await transport.call_tool("mail_missing", {})
                assert isinstance(unknown, MCPToolCallOutcome)
                assert unknown.is_error is True
                assert unknown.has_structured_content is False
                unknown_text = json.dumps(unknown.content)
                assert "Unknown tool" in unknown_text
                assert "mail_missing" in unknown_text
                _assert_no_secrets(unknown_text, imap_host="127.0.0.1")
            finally:
                await transport.close()
        finally:
            await imap.aclose()

    asyncio.run(exercise())


def test_stdio_real_process_legacy_initialize_list_and_call(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def exercise() -> tuple[list[str], str, UUID]:
        imap = FakeImapServer(messages={7: _raw_message()})
        await imap.start()
        try:
            config_path, account_id, _cipher = await _prepare_async(
                postgres_dsn,
                tmp_path,
                imap_host="127.0.0.1",
                imap_port=imap.port,
                imap_tls=False,
            )
            requests: list[dict[str, object]] = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": PROTOCOL_VERSION_LEGACY,
                        "capabilities": {},
                        "clientInfo": {"name": "pda", "version": "1.0.0"},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                },
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "mail_list_accounts",
                        "arguments": {},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "mail_get",
                        "arguments": {
                            "account_id": str(account_id),
                            "uid": 7,
                        },
                    },
                },
            ]
            payload = "".join(json.dumps(item) + "\n" for item in requests)
            process = await asyncio.to_thread(
                subprocess.Popen,
                [
                    sys.executable,
                    "-m",
                    "pda_mail_mcp",
                    "--transport",
                    "stdio",
                    "--config",
                    str(config_path),
                ],
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            def converse() -> tuple[list[str], str]:
                assert process.stdin is not None
                assert process.stdout is not None
                assert process.stderr is not None
                process.stdin.write(payload)
                process.stdin.flush()
                lines = [
                    process.stdout.readline() for _ in range(4)
                ]
                process.stdin.close()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                stderr_text = process.stderr.read()
                return lines, stderr_text

            try:
                lines, stderr_text = await asyncio.to_thread(converse)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            return lines, stderr_text, account_id
        finally:
            await imap.aclose()

    lines, stderr_text, account_id = asyncio.run(exercise())
    responses = [json.loads(line) for line in lines if line]
    by_id = {item["id"]: item for item in responses if "id" in item}
    assert set(by_id) == {1, 2, 3, 4}

    init = by_id[1]["result"]
    assert init["protocolVersion"] == PROTOCOL_VERSION_LEGACY
    assert init["serverInfo"]["name"] == "pda-mail"
    assert "tools" in init["capabilities"]

    tools = by_id[2]["result"]["tools"]
    assert {tool["name"] for tool in tools} == {
        "mail_list_accounts",
        "mail_search",
        "mail_get",
        "mail_mark_read",
        "mail_send",
    }

    accounts = by_id[3]["result"]
    assert accounts.get("isError") is not True
    assert accounts["structuredContent"]["accounts"][0]["id"] == str(
        account_id
    )
    assert accounts["content"][0]["type"] == "text"

    fetched = by_id[4]["result"]
    assert fetched.get("isError") is not True
    message = fetched["structuredContent"]["message"]
    assert message["uid"] == 7
    assert message["body_text"] == "Hello body text with details"

    output = "".join(lines) + stderr_text
    for secret in (
        IMAP_SECRET,
        SMTP_SECRET,
        "127.0.0.1",
        "smtp.example.test",
    ):
        assert secret not in output


def _spec_integration(spec: MailMCPStdioSpec) -> Integration:
    now = datetime.now(UTC)
    return Integration(
        id=uuid4(),
        owner_id=uuid4(),
        label="mail",
        kind=IntegrationKind.MCP_STDIO,
        command=spec.command,
        args=spec.args,
        cwd=spec.cwd,
        enabled=True,
        created_at=now,
        updated_at=now,
    )


def test_stdio_real_process_mail_mcp_spec_scopes_accounts(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def exercise() -> None:
        config_path, account_a, account_b = await _prepare_scoped_async(
            postgres_dsn, tmp_path
        )
        key_material = json.loads(
            (tmp_path / "chat-keys.json").read_text(encoding="utf-8")
        )["1"]
        dsn_parts = urlsplit(postgres_dsn)
        secrets = (
            ACCOUNT_A_IMAP_USERNAME,
            ACCOUNT_A_IMAP_SECRET,
            ACCOUNT_A_SMTP_USERNAME,
            ACCOUNT_A_SMTP_SECRET,
            ACCOUNT_B_IMAP_USERNAME,
            ACCOUNT_B_IMAP_SECRET,
            ACCOUNT_B_SMTP_USERNAME,
            ACCOUNT_B_SMTP_SECRET,
            key_material,
            postgres_dsn,
            f"{dsn_parts.hostname}:{dsn_parts.port}",
        )

        def assert_no_leak(text: str) -> None:
            for secret in secrets:
                assert secret not in text

        spec = build_mail_mcp_stdio_spec(config_path, account_ids=[account_a])
        assert spec.cwd is None
        scoped = StdioTransport(
            _spec_integration(spec),
            command_allowlist=frozenset({spec.command}),
            timeout=30.0,
        )
        try:
            _assert_tool_schemas(await scoped.list_tools())

            listed = await scoped.call_tool("mail_list_accounts", {})
            success = _assert_success_outcome(
                listed, imap_host="imap.example.test"
            )
            accounts_payload = success.structured_content
            assert isinstance(accounts_payload, dict)
            assert accounts_payload["accounts"] == [
                {
                    "id": str(account_a),
                    "label": "work",
                    "mode": "smtp_imap",
                    "enabled": True,
                    "access": {"read": True, "write": False},
                }
            ]
            listed_text = json.dumps(accounts_payload)
            assert str(account_b) not in listed_text
            assert_no_leak(listed_text)
            assert_no_leak(json.dumps(success.content))

            denied = await scoped.call_tool(
                "mail_search",
                {"account_id": str(account_b), "query": "hello"},
            )
            _assert_error_outcome(denied, "mail_account_access_denied")
            assert_no_leak(json.dumps(denied.content))
        finally:
            await scoped.close()

        unscoped_spec = build_mail_mcp_stdio_spec(config_path)
        assert unscoped_spec.cwd is None
        unscoped = StdioTransport(
            _spec_integration(unscoped_spec),
            command_allowlist=frozenset({unscoped_spec.command}),
            timeout=30.0,
        )
        try:
            all_listed = await unscoped.call_tool("mail_list_accounts", {})
            all_success = _assert_success_outcome(
                all_listed, imap_host="imap.example.test"
            )
            all_payload = all_success.structured_content
            assert isinstance(all_payload, dict)
            assert {
                item["id"] for item in all_payload["accounts"]
            } == {str(account_a), str(account_b)}
            assert_no_leak(json.dumps(all_payload))
            assert_no_leak(json.dumps(all_success.content))
        finally:
            await unscoped.close()
            reset_stdio_processes()

    asyncio.run(exercise())
    assert not stdio_module._STDIO_PROCESSES


def test_stdio_pda_mcp_transport_timeout_terminates_process_and_cleans_home(
    monkeypatch: pytest.MonkeyPatch, postgres_dsn: str, tmp_path: Path
) -> None:
    config_path, _account_id = _prepare(postgres_dsn, tmp_path)
    spawned: list[subprocess.Popen[bytes]] = []
    homes: list[Path] = []
    captured_env: dict[str, str] = {}
    real_popen = stdio_module.subprocess.Popen

    def capturing_popen(
        args: object, **kwargs: object
    ) -> subprocess.Popen[bytes]:
        process = real_popen(args, **kwargs)  # type: ignore[arg-type]
        spawned.append(process)
        env = kwargs.get("env")
        if isinstance(env, dict):
            captured_env.update(env)
            home = env.get("HOME")
            if isinstance(home, str):
                homes.append(Path(home))
        return process

    monkeypatch.setattr(stdio_module.subprocess, "Popen", capturing_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _stdio_integration(config_path),
            command_allowlist=frozenset({sys.executable}),
            cwd_allowlist=frozenset({str(ROOT)}),
            timeout=0.05,
        )
        try:
            with pytest.raises(TransportTimeout) as exc:
                await transport.list_tools()
            _assert_no_secrets(str(exc.value), imap_host="127.0.0.1")
        finally:
            await transport.close()

    asyncio.run(exercise())
    assert spawned
    assert all(process.poll() is not None for process in spawned)
    assert homes and all(not home.exists() for home in homes)
    assert not stdio_module._STDIO_PROCESSES
    _assert_no_secrets(json.dumps(captured_env), imap_host="127.0.0.1")


def test_stdio_pda_mcp_transport_cancellation_terminates_process(
    monkeypatch: pytest.MonkeyPatch, postgres_dsn: str, tmp_path: Path
) -> None:
    config_path, _account_id = _prepare(postgres_dsn, tmp_path)
    spawned: list[subprocess.Popen[bytes]] = []
    homes: list[Path] = []
    real_popen = stdio_module.subprocess.Popen

    def capturing_popen(
        args: object, **kwargs: object
    ) -> subprocess.Popen[bytes]:
        process = real_popen(args, **kwargs)  # type: ignore[arg-type]
        spawned.append(process)
        env = kwargs.get("env")
        if isinstance(env, dict):
            home = env.get("HOME")
            if isinstance(home, str):
                homes.append(Path(home))
        return process

    monkeypatch.setattr(stdio_module.subprocess, "Popen", capturing_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _stdio_integration(config_path),
            command_allowlist=frozenset({sys.executable}),
            cwd_allowlist=frozenset({str(ROOT)}),
            timeout=30.0,
        )
        try:
            task = asyncio.create_task(transport.list_tools())
            deadline = time.monotonic() + 10
            while not spawned and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert spawned
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            await transport.close()

    asyncio.run(exercise())
    assert all(process.poll() is not None for process in spawned)
    assert homes and all(not home.exists() for home in homes)
    assert not stdio_module._STDIO_PROCESSES


def test_http_asgi_pda_mcp_transport_latest_and_errors(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def exercise() -> None:
        imap = FakeImapServer(messages={7: _raw_message()})
        await imap.start()
        engine: Any = None
        try:
            _config_path, account_id, cipher = await _prepare_async(
                postgres_dsn,
                tmp_path,
                imap_host="127.0.0.1",
                imap_port=imap.port,
                imap_tls=False,
            )
            deps, engine = await _postgres_mail_dependencies(
                postgres_dsn, cipher
            )
            app = create_mail_server(deps).http_app(path="/mcp")
            transport = StreamableHttpTransport(
                _http_integration(),
                transport=httpx2.ASGITransport(app=app),
                timeout=10.0,
            )
            async with app.lifespan(app):
                tools = await transport.list_tools()
                _assert_tool_schemas(tools)

                accounts = await transport.call_tool("mail_list_accounts", {})
                success = _assert_success_outcome(
                    accounts, imap_host="127.0.0.1"
                )
                _assert_accounts(
                    success.structured_content,
                    account_id,
                    imap_host="127.0.0.1",
                )

                search = await transport.call_tool(
                    "mail_search",
                    {"account_id": str(account_id), "query": "hello"},
                )
                search_data = _assert_success_outcome(
                    search, imap_host="127.0.0.1"
                ).structured_content
                assert search_data["messages"][0]["uid"] == 7

                fetched = await transport.call_tool(
                    "mail_get",
                    {"account_id": str(account_id), "uid": 7},
                )
                fetched_data = _assert_success_outcome(
                    fetched, imap_host="127.0.0.1"
                ).structured_content
                assert fetched_data["message"]["uid"] == 7

                invalid = await transport.call_tool(
                    "mail_search",
                    {"account_id": str(account_id), "limit": 0},
                )
                _assert_error_outcome(invalid, "invalid_arguments")

                denied = await transport.call_tool(
                    "mail_send",
                    {
                        "account_id": str(account_id),
                        "to": ["ops@example.test"],
                    },
                )
                _assert_error_outcome(
                    denied, "mail_policy_write_not_allowed"
                )

                unknown = await transport.call_tool("mail_missing", {})
                assert isinstance(unknown, MCPToolCallOutcome)
                assert unknown.is_error is True
                _assert_no_secrets(
                    json.dumps(unknown.content), imap_host="127.0.0.1"
                )
        finally:
            if engine is not None:
                await engine.dispose()
            await imap.aclose()

    asyncio.run(exercise())


def test_http_asgi_pda_mcp_transport_legacy_initialize_fallback(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def exercise() -> None:
        imap = FakeImapServer(messages={7: _raw_message()})
        await imap.start()
        engine: Any = None
        try:
            _config_path, account_id, cipher = await _prepare_async(
                postgres_dsn,
                tmp_path,
                imap_host="127.0.0.1",
                imap_port=imap.port,
                imap_tls=False,
            )
            deps, engine = await _postgres_mail_dependencies(
                postgres_dsn, cipher
            )
            app = create_mail_server(deps).http_app(path="/mcp")
            seen: list[str] = []

            def intercept(
                payload: dict[str, object],
            ) -> tuple[int, bytes] | None:
                method = payload.get("method")
                if isinstance(method, str):
                    seen.append(method)
                if method == "server/discover":
                    return (404, b'{"error":"not_found"}')
                return None

            legacy_app = _InterceptApp(app, intercept)
            transport = StreamableHttpTransport(
                _http_integration(),
                transport=httpx2.ASGITransport(app=legacy_app),
                timeout=10.0,
            )
            async with app.lifespan(app):
                tools = await transport.list_tools()
                _assert_tool_schemas(tools)

                accounts = await transport.call_tool("mail_list_accounts", {})
                success = _assert_success_outcome(
                    accounts, imap_host="127.0.0.1"
                )
                _assert_accounts(
                    success.structured_content,
                    account_id,
                    imap_host="127.0.0.1",
                )

                fetched = await transport.call_tool(
                    "mail_get",
                    {"account_id": str(account_id), "uid": 7},
                )
                fetched_data = _assert_success_outcome(
                    fetched, imap_host="127.0.0.1"
                ).structured_content
                assert fetched_data["message"]["uid"] == 7

                invalid = await transport.call_tool(
                    "mail_search",
                    {"account_id": str(account_id), "limit": 0},
                )
                _assert_error_outcome(invalid, "invalid_arguments")

            assert seen[0] == "server/discover"
            assert "initialize" in seen
            assert "notifications/initialized" in seen
            assert "tools/list" in seen
            assert "tools/call" in seen
        finally:
            if engine is not None:
                await engine.dispose()
            await imap.aclose()

    asyncio.run(exercise())


def test_http_real_process_pda_mcp_transport_latest(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def exercise() -> None:
        imap = FakeImapServer(messages={7: _raw_message()})
        await imap.start()
        try:
            config_path, account_id, _cipher = await _prepare_async(
                postgres_dsn,
                tmp_path,
                imap_host="127.0.0.1",
                imap_port=imap.port,
                imap_tls=False,
            )
            port = _free_port()
            log_path = tmp_path / "http-transport.log"
            with log_path.open("w", encoding="utf-8") as log:
                process = await asyncio.to_thread(
                    subprocess.Popen,
                    [
                        sys.executable,
                        "-m",
                        "pda_mail_mcp",
                        "--transport",
                        "http",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--config",
                        str(config_path),
                    ],
                    cwd=ROOT,
                    stdout=log,
                    stderr=log,
                )
                try:

                    async def forward(
                        request: httpx2.Request,
                    ) -> httpx2.Response:
                        headers = {
                            key: value
                            for key, value in request.headers.items()
                            if key.lower()
                            not in {"host", "content-length", "connection"}
                        }
                        async with httpx2.AsyncClient(
                            trust_env=False, timeout=10.0
                        ) as client:
                            upstream = await client.request(
                                request.method,
                                f"http://127.0.0.1:{port}/mcp",
                                content=await request.aread(),
                                headers=headers,
                            )
                        return httpx2.Response(
                            upstream.status_code,
                            headers=upstream.headers,
                            content=upstream.content,
                            request=request,
                        )

                    transport = StreamableHttpTransport(
                        _http_integration(),
                        transport=httpx2.MockTransport(forward),
                        timeout=10.0,
                    )
                    deadline = time.monotonic() + 20
                    last_error: Exception | None = None
                    tools: list[dict[str, object]] | None = None
                    while time.monotonic() < deadline:
                        if process.poll() is not None:
                            raise AssertionError(
                                "mail MCP HTTP server exited with "
                                f"{process.returncode}"
                            )
                        try:
                            tools = await transport.list_tools()
                            break
                        except Exception as exc:  # noqa: BLE001
                            last_error = exc
                            reset_transport_caches()
                            await asyncio.sleep(0.2)
                    assert tools is not None, (
                        f"mail MCP HTTP server did not start: {last_error}"
                    )
                    _assert_tool_schemas(tools)

                    accounts = await transport.call_tool(
                        "mail_list_accounts", {}
                    )
                    success = _assert_success_outcome(
                        accounts, imap_host="127.0.0.1"
                    )
                    _assert_accounts(
                        success.structured_content,
                        account_id,
                        imap_host="127.0.0.1",
                    )

                    fetched = await transport.call_tool(
                        "mail_get",
                        {"account_id": str(account_id), "uid": 7},
                    )
                    fetched_data = _assert_success_outcome(
                        fetched, imap_host="127.0.0.1"
                    ).structured_content
                    assert fetched_data["message"]["uid"] == 7
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            for secret in (IMAP_SECRET, SMTP_SECRET, "smtp.example.test"):
                assert secret not in log_text
        finally:
            await imap.aclose()

    asyncio.run(exercise())


def test_http_asgi_pda_mcp_transport_invalid_responses_are_bounded(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def exercise() -> None:
        _config_path, _account_id, cipher = await _prepare_async(
            postgres_dsn, tmp_path
        )
        deps, engine = await _postgres_mail_dependencies(
            postgres_dsn, cipher
        )
        try:
            app = create_mail_server(deps).http_app(path="/mcp")

            def intercept(
                payload: dict[str, object],
            ) -> tuple[int, bytes] | None:
                method = payload.get("method")
                if method == "tools/list":
                    return (200, b"not-json")
                if method == "tools/call":
                    body = json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": payload.get("id"),
                            "result": {"structuredContent": {}},
                        }
                    ).encode()
                    return (200, body)
                return None

            broken_app = _InterceptApp(app, intercept)
            transport = StreamableHttpTransport(
                _http_integration(),
                transport=httpx2.ASGITransport(app=broken_app),
                timeout=10.0,
            )
            async with app.lifespan(app):
                with pytest.raises(
                    TransportUnavailable,
                    match="transport_invalid_response",
                ) as list_error:
                    await transport.list_tools()
                _assert_no_secrets(
                    str(list_error.value), imap_host="127.0.0.1"
                )
                with pytest.raises(
                    TransportUnavailable,
                    match="transport_invalid_response",
                ) as call_error:
                    await transport.call_tool("mail_list_accounts", {})
                _assert_no_secrets(
                    str(call_error.value), imap_host="127.0.0.1"
                )
        finally:
            await engine.dispose()

    asyncio.run(exercise())
