"""Explicit server configuration and operator-only token delivery."""

import argparse
import asyncio
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from fastapi import FastAPI
from pydantic import ConfigDict

from pda_api.auth import AuthService, AuthSettings, install_auth
from pda_persistence.auth import PostgresAuthStore


class ProcessSettings(AuthSettings):
    model_config = ConfigDict(extra="forbid", frozen=True)
    postgres_ref: Path


def configured_app(path: Path) -> FastAPI:
    from pda_api.main import create_app

    settings = ProcessSettings.model_validate_json(path.read_bytes())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with asyncpg.create_pool(
            settings.postgres_ref.read_text().strip(),
            min_size=1,
            max_size=4,
            timeout=3,
            command_timeout=3,
        ) as pool:
            app.state.auth.store = PostgresAuthStore(pool)
            yield
            app.state.auth.store = None

    app = create_app(origin=settings.origin, lifespan=lifespan)
    install_auth(app, settings)
    return app


async def bootstrap(config: Path, output: Path) -> None:
    settings = ProcessSettings.model_validate_json(config.read_bytes())
    # Refuse overwrite. No token is printed or passed on a command line.
    descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        async with asyncpg.create_pool(
            settings.postgres_ref.read_text().strip(),
            min_size=1,
            max_size=1,
            timeout=3,
            command_timeout=3,
        ) as pool:
            service = AuthService(settings, PostgresAuthStore(pool))
            token = secrets.token_urlsafe(32)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                handle.write(token)
                handle.flush()
                os.fsync(handle.fileno())
            await service.bootstrap(token, time.time() + 600)
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    finally:
        if descriptor >= 0:
            os.close(descriptor)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--token-output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(bootstrap(args.config, args.token_output))
