"""Explicit server configuration and operator-only token delivery."""

import argparse
import asyncio
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from pydantic import ConfigDict, PositiveFloat, PositiveInt

from pda_api.auth import AuthService, AuthSettings, install_auth
from pda_api.providers import ProviderAPISettings, install_providers
from pda_emotion import EmotionEngine
from pda_persistence.auth import PostgresAuthStore
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.emotion import PostgresEmotionStore
from pda_persistence.providers import PostgresProviderStore
from pda_persistence.settings import ChatCipher
from pda_persistence.tools import PostgresToolStore


class ProcessSettings(AuthSettings):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    postgres_ref: Path
    tool_call_ttl: PositiveInt = 300
    tool_timeout_seconds: PositiveFloat = 10
    provider_keys_ref: Path | None = None
    provider_active_key_version: PositiveInt = 1
    provider_slot_root: Path | None = None


def configured_app(path: Path) -> FastAPI:
    from pda_api.main import create_app

    settings = ProcessSettings.model_validate_json(path.read_bytes())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_engine(
            settings.postgres_ref.read_text().strip(),
            pool_size=4,
            pool_timeout=3.0,
            command_timeout=3.0,
        )
        sessions = create_sessionmaker(engine)
        try:
            app.state.auth.store = PostgresAuthStore(sessions)
            app.state.emotion = EmotionEngine(PostgresEmotionStore(sessions))
            app.state.tools.repository = PostgresToolStore(sessions)
            app.state.tools.ttl = settings.tool_call_ttl
            app.state.tools.timeout = settings.tool_timeout_seconds
            if settings.provider_keys_ref is not None:
                cipher = ChatCipher.read(
                    settings.provider_keys_ref, settings.provider_active_key_version
                )
                app.state.providers_store = PostgresProviderStore(sessions, cipher)
            try:
                yield
            finally:
                app.state.auth.store = None
                app.state.emotion = None
                app.state.tools.repository = None
                app.state.providers_store = None
        finally:
            await engine.dispose()

    app = create_app(origin=settings.origin, lifespan=lifespan)
    install_auth(app, settings)
    install_providers(
        app,
        settings=ProviderAPISettings(slot_root=settings.provider_slot_root),
    )
    return app


async def bootstrap(config: Path, output: Path) -> None:
    settings = ProcessSettings.model_validate_json(config.read_bytes())
    # Refuse overwrite. No token is printed or passed on a command line.
    descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        engine = create_engine(
            settings.postgres_ref.read_text().strip(),
            pool_size=1,
            pool_timeout=3.0,
            command_timeout=3.0,
        )
        try:
            sessions = create_sessionmaker(engine)
            service = AuthService(settings, PostgresAuthStore(sessions))
            token = secrets.token_urlsafe(32)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                handle.write(token)
                handle.flush()
                os.fsync(handle.fileno())
            await service.bootstrap(token, time.time() + 600)
        finally:
            await engine.dispose()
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
