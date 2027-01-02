"""CLI entry point: ``python -m pda_mail_mcp --transport stdio|http`` (ADR-021)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.server.lifespan import Lifespan, lifespan
from sqlalchemy import select

from pda_mail.client import MailService
from pda_mail.service import MailAccountService
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    load_install_config,
    resolve_config_path,
)
from pda_persistence.mail import PostgresMailStore
from pda_persistence.schema import owner
from pda_persistence.settings import ChatCipher

from .server import MailMCPDependencies, build_mail_server


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pda_mail_mcp")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument(
        "--account-id",
        action="append",
        dest="account_ids",
        default=[],
        help="Restrict the server to this mail account id (repeatable).",
    )
    return parser


def _parse_account_ids(values: list[str]) -> frozenset[UUID] | None:
    if not values:
        return None
    try:
        return frozenset(UUID(value) for value in values)
    except ValueError:
        raise ValueError("mail_mcp_invalid_account_id") from None


def _server_lifespan(
    install: InstallConfig, allowed_account_ids: frozenset[UUID] | None = None
) -> Lifespan:
    config = install.server

    @lifespan
    async def _lifespan(_server: FastMCP) -> AsyncIterator[dict[str, object]]:
        try:
            cipher = ChatCipher.read(config.chat_keys_ref, config.active_key_version)
        except OSError, ValueError:
            raise RuntimeError("mail_keys_unavailable") from None
        engine = create_engine(
            config.postgres_dsn,
            pool_size=2,
            pool_timeout=5.0,
            command_timeout=5.0,
        )
        sessions = create_sessionmaker(engine)
        try:
            try:
                async with sessions() as session:
                    owner_id = (
                        await session.execute(select(owner.c.id).limit(1))
                    ).scalar_one_or_none()
            except Exception:  # noqa: BLE001 - never expose connection details
                raise RuntimeError("mail_storage_unavailable") from None
            if owner_id is None:
                raise RuntimeError("owner_missing")
            store = PostgresMailStore(sessions, cipher)
            yield {
                "deps": MailMCPDependencies(
                    owner_id=owner_id,
                    accounts=MailAccountService(store),
                    mail=MailService(store),
                    allowed_account_ids=allowed_account_ids,
                )
            }
        finally:
            await engine.dispose()

    return _lifespan


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not 1 <= args.port <= 65535:
        print("mail_mcp_invalid_port", file=sys.stderr)
        return 2
    try:
        allowed_account_ids = _parse_account_ids(args.account_ids)
    except ValueError:
        print("mail_mcp_invalid_account_id", file=sys.stderr)
        return 2
    try:
        install = load_install_config(resolve_config_path(args.config))
    except InstallConfigError as exc:
        print(f"mail_mcp_config_error code={exc.code}", file=sys.stderr)
        return 2
    server = build_mail_server(_server_lifespan(install, allowed_account_ids))
    try:
        if args.transport == "stdio":
            server.run(transport="stdio", show_banner=False)
        else:
            server.run(
                transport="http",
                host=args.host,
                port=args.port,
                show_banner=False,
            )
    except Exception:  # noqa: BLE001 - never echo configuration or secrets
        print("mail_mcp_start_failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
