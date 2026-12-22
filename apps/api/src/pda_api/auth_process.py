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
from pydantic import ConfigDict, PositiveFloat, PositiveInt

from pda_api.auth import AuthService, AuthSettings, install_auth
from pda_api.providers import ProviderAPISettings, install_providers
from pda_emotion import EmotionEngine
from pda_persistence.auth import PostgresAuthStore
from pda_persistence.emotion import PostgresEmotionStore
from pda_persistence.providers import PostgresProviderStore
from pda_persistence.settings import ChatCipher
from pda_persistence.tools import PostgresToolStore
from pda_security.tools import ApprovalSigner


class ProcessSettings(AuthSettings):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    postgres_ref: Path
    tool_approval_key_ref: Path | None = None
    tool_call_ttl: PositiveInt = 300
    tool_timeout_seconds: PositiveFloat = 10
    provider_keys_ref: Path | None = None
    provider_active_key_version: PositiveInt = 1
    provider_slot_root: Path | None = None
    provider_allowed_local_hosts: tuple[str, ...] = ()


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
            app.state.emotion = EmotionEngine(PostgresEmotionStore(pool))
            app.state.tools.repository = PostgresToolStore(pool)
            app.state.tools.ttl = settings.tool_call_ttl
            app.state.tools.timeout = settings.tool_timeout_seconds
            if settings.tool_approval_key_ref is not None:
                app.state.tools.signer = ApprovalSigner(
                    settings.tool_approval_key_ref.read_bytes()
                )
            if settings.provider_keys_ref is not None:
                cipher = ChatCipher.read(
                    settings.provider_keys_ref, settings.provider_active_key_version
                )
                app.state.providers_store = PostgresProviderStore(pool, cipher)
            try:
                yield
            finally:
                app.state.auth.store = None
                app.state.emotion = None
                app.state.tools.repository = None
                app.state.tools.signer = None
                app.state.providers_store = None

    app = create_app(origin=settings.origin, lifespan=lifespan)
    install_auth(app, settings)
    install_providers(
        app,
        settings=ProviderAPISettings(
            allowed_local_hosts=settings.provider_allowed_local_hosts,
            slot_root=settings.provider_slot_root,
        ),
    )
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
