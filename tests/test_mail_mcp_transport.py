"""Seam: mail MCP process startup over STDIO and Streamable HTTP (ADR-021)."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from sqlalchemy import insert

from pda_mail.model import (
    MailAccess,
    MailAccountCreateRecord,
    MailEndpointCreate,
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

ROOT = Path(__file__).resolve().parent.parent
IMAP_SECRET = "imap-mcp-plaintext-secret"
SMTP_SECRET = "smtp-mcp-plaintext-secret"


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


async def _seed(dsn: str, cipher) -> UUID:
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        owner_id = uuid4()
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresMailStore(sessions, cipher)
        account = await store.create_account(
            owner_id,
            MailAccountCreateRecord(
                label="work",
                mode="smtp_imap",
                enabled=True,
                access=MailAccess(read=True, write=False),
                smtp=MailEndpointCreate(
                    host="smtp.example.test",
                    port=587,
                    tls=True,
                    username="sender@example.test",
                    password=SMTP_SECRET,
                ),
                imap=MailEndpointCreate(
                    host="imap.example.test",
                    port=993,
                    tls=True,
                    username="reader@example.test",
                    password=IMAP_SECRET,
                ),
            ),
        )
        return account.id
    finally:
        await engine.dispose()


def _prepare(postgres_dsn: str, tmp_path: Path) -> tuple[Path, UUID]:
    async def prepare() -> UUID:
        await apply_migrations(postgres_dsn, ROOT / "migrations")
        cipher = ensure_key_ring(tmp_path / "chat-keys.json", 1)
        return await _seed(postgres_dsn, cipher)

    account_id = asyncio.run(prepare())
    config = InstallConfig(
        schema_version=1,
        server=_server_config(postgres_dsn, tmp_path / "chat-keys.json"),
    )
    config_path = tmp_path / "config.yaml"
    write_install_config(config_path, config)
    return config_path, account_id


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
        transport = StdioTransport(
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
