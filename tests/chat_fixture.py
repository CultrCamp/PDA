"""Synthetic-only entry points for isolated Compose and integration tests."""

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from secrets import compare_digest
from uuid import UUID, uuid4

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from fastapi.security import HTTPBasic
from fastapi.staticfiles import StaticFiles

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.main import create_app
from pda_persistence.migrations import apply_migrations
from pda_persistence.postgres import PostgresChat
from pda_persistence.resources import open_chat
from pda_persistence.settings import ChatSettings
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMEvent,
    LLMRateLimited,
    LLMRequest,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_worker.chat import ChatWorker

MODEL = "mock-text"


class SmokeProvider:
    def __init__(self) -> None:
        self._requests: dict[UUID, MockLLMProvider] = {}

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        scenario = request.messages[-1].text
        if scenario == "/math":
            deltas = (
                "리만 제타 함수는 ",
                "$\\zeta(s)=\\sum_{n=1}^{\\infty} n^{-s}$",
                " 로 정의됩니다. ",
                "$$\\zeta(2)=\\frac{\\pi^2}{6}$$",
                " 로 알려져 있습니다.",
            )
        elif scenario == "/slow":
            deltas = ("응답 중… ",) * 18
        else:
            deltas = ("모의 응답입니다. ", "메시지를 받았어요.")
        provider = MockLLMProvider(
            model=MODEL,
            deltas=deltas,
            failure=LLMRateLimited if scenario == "/fail" else None,
        )
        self._requests[request.request_id] = provider
        try:
            async with aclosing(provider.stream(request)) as stream:
                async for event in stream:
                    await asyncio.sleep(0.13)
                    yield event
        finally:
            del self._requests[request.request_id]

    async def cancel(self, request_id: UUID) -> CancelResult:
        provider = self._requests.get(request_id)
        if provider is not None:
            return await provider.cancel(request_id)
        # This fixture has no remote process. Gateway reconciliation holds the OS lock.
        return CancelResult.CONFIRMED


async def seed(settings: ChatSettings, migrations_dir: Path | None = None) -> None:
    dsn = settings.postgres_ref.read_text().strip()
    if migrations_dir is None:
        candidate = Path("/app/migrations")
        if not candidate.is_dir():
            candidate = Path(__file__).resolve().parents[1] / "migrations"
        migrations_dir = candidate
    await apply_migrations(dsn, migrations_dir)
    connection = await asyncpg.connect(dsn, timeout=3, command_timeout=3)
    try:
        async with connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(8162292)")
            owner = await connection.fetchval("SELECT id FROM owner")
            directory = settings.gateway_slot_directory
            if owner == settings.owner_id:
                LLMSlotStore(directory, subscription_id=settings.owner_id).request_id()
                return
            if owner is not None:
                raise RuntimeError("Smoke fixture requires an isolated database")
            persona = uuid4()
            await connection.execute(
                "INSERT INTO owner (id) VALUES ($1)", settings.owner_id
            )
            await connection.execute(
                "INSERT INTO persona (id, owner_id, name, core_version) VALUES ($1,$2,'Main',1)",
                persona,
                settings.owner_id,
            )
            await connection.execute(
                "INSERT INTO persona_traits (persona_id, tone) VALUES ($1,'concise and kind')",
                persona,
            )
            await connection.execute(
                "INSERT INTO conversation (id, owner_id, persona_id) VALUES ($1,$2,$3)",
                uuid4(),
                settings.owner_id,
                persona,
            )
            if not directory.exists():
                LLMSlotStore.initialize(directory, subscription_id=settings.owner_id)
            else:
                LLMSlotStore(directory, subscription_id=settings.owner_id).request_id()
    finally:
        await connection.close()


def worker(store: PostgresChat, settings: ChatSettings) -> ChatWorker:
    directory = settings.gateway_slot_directory
    provider = SmokeProvider()
    gateway = LLMGateway(
        provider,
        slot_store=LLMSlotStore(directory, subscription_id=settings.owner_id),
        timeout_seconds=4,
    )
    return ChatWorker(store, MainAgent(gateway, MODEL), settings.owner_id)


def fixture_app(
    settings: ChatSettings,
    password: str,
    origin: str,
) -> FastAPI:
    basic = HTTPBasic(auto_error=False)

    async def authorize(request: Request) -> UUID:
        credentials = await basic(request)
        if (
            credentials is None
            or credentials.username != "fixture"
            or not compare_digest(credentials.password.encode(), password.encode())
        ):
            raise HTTPException(
                401, headers={"WWW-Authenticate": 'Basic realm="PDA smoke"'}
            )
        return settings.owner_id

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        async with open_chat(settings) as (store, wakeup):
            app.state.chat = store
            app.state.diagnostics = store
            app.state.wakeup = wakeup
            yield

    return create_app(authorize=authorize, origin=origin, lifespan=lifespan)


def read_settings() -> ChatSettings:
    return ChatSettings.read(Path(os.environ["PDA_SMOKE_CONFIG"]))


def compose_app() -> FastAPI:
    app = fixture_app(
        read_settings(),
        Path(os.environ["PDA_SMOKE_OWNER_REF"]).read_text().strip(),
        os.environ["PDA_SMOKE_ORIGIN"],
    )
    web = Path("/app/web")
    if web.is_dir():
        app.mount("/", StaticFiles(directory=web, html=True), name="web")
    return app


async def run_worker() -> None:
    settings = read_settings()
    async with open_chat(settings) as (store, wakeup):
        await worker(store, settings).run(wakeup)


if __name__ == "__main__":
    import sys

    asyncio.run(seed(read_settings()) if sys.argv[1:] == ["seed"] else run_worker())
