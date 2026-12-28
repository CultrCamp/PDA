"""Synthetic-only entry points for isolated Compose and integration tests."""

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from secrets import compare_digest
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.security import HTTPBasic
from sqlalchemy import func, insert, select

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_api.main import create_app
from pda_api.static_routes import install_pwa_static_routes
from pda_emotion import EmotionEngine
from pda_notifications.service import NotificationService
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.emotion import PostgresEmotionStore
from pda_persistence.notifications import (
    PostgresNotificationPolicyStore,
    PostgresNotificationStore,
)
from pda_persistence.postgres import PostgresChat
from pda_persistence.resources import open_chat
from pda_persistence.schema import conversation, owner, persona, persona_traits
from pda_persistence.settings import ChatCipher, ChatSettings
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
        elif scenario == "/delayed":
            await asyncio.sleep(1.5)
            deltas = ("지연 응답입니다.",)
        elif scenario == "/widget":
            deltas = (
                '{"version":1,"chat":"위젯 응답","voice":"위젯 응답","parts":[',
                '{"type":"text","text":"위젯 응답"},',
                (
                    '{"type":"widget","mode":"generated","template":'
                    '"<p class=\\"inline-widget\\">{{ value }}</p>",'
                    '"data":{"value":"위젯 데이터"}},'
                ),
                (
                    '{"type":"widget","mode":"generated","template":'
                    '"<p class=\\"screen-widget\\">{{ value }}</p>",'
                    '"data":{"value":"전용 화면 데이터"}}]}'
                ),
            )
        elif scenario == "/widget-single":
            deltas = (
                '{"version":1,"chat":"단일 위젯 응답","voice":"단일 위젯 응답","parts":[',
                '{"type":"text","text":"단일 위젯 응답"},',
                (
                    '{"type":"widget","mode":"generated","template":'
                    '"<p class=\\"single-widget\\">{{ value }}</p>",'
                    '"data":{"value":"단일 위젯 데이터"}}]}'
                ),
            )
        elif scenario == "/widget-legacy":
            deltas = (
                '{"version":1,"chat":"레거시 위젯 응답","voice":"레거시 위젯 응답","parts":[',
                '{"type":"text","text":"레거시 위젯 응답"},',
                (
                    '{"type":"widget","mode":"generated","placement":"inline",'
                    '"template":"<p class=\\"legacy-inline-widget\\">{{ value }}</p>",'
                    '"data":{"value":"레거시 인라인 데이터"}},'
                ),
                (
                    '{"type":"widget","mode":"generated","placement":"screen",'
                    '"template":"<p class=\\"legacy-screen-widget\\">{{ value }}</p>",'
                    '"data":{"value":"레거시 화면 데이터"}}]}'
                ),
            )
        elif scenario == "/widget-slow":
            slow_chunks = ("느린 위젯 응답 ",) * 14
            slow_text = "".join(slow_chunks)
            deltas = (
                '{"version":1,"chat":"',
                *slow_chunks,
                f'","voice":"{slow_text}","parts":[',
                f'{{"type":"text","text":"{slow_text}"}},',
                (
                    '{"type":"widget","mode":"generated","template":'
                    '"<p class=\\"slow-widget\\">{{ value }}</p>",'
                    '"data":{"value":"느린 위젯 데이터"}}]}'
                ),
            )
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
    engine = create_engine(dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(8162292)))
            existing = (await session.execute(select(owner.c.id))).scalar_one_or_none()
            directory = settings.gateway_slot_directory
            if existing == settings.owner_id:
                LLMSlotStore(directory, subscription_id=settings.owner_id).request_id()
                return
            if existing is not None:
                raise RuntimeError("Smoke fixture requires an isolated database")
            persona_id = uuid4()
            await session.execute(insert(owner).values(id=settings.owner_id))
            await session.execute(
                insert(persona).values(
                    id=persona_id,
                    owner_id=settings.owner_id,
                    name="Main",
                    core_version=1,
                )
            )
            await session.execute(
                insert(persona_traits).values(
                    persona_id=persona_id, tone="concise and kind"
                )
            )
            await session.execute(
                insert(conversation).values(
                    id=uuid4(),
                    owner_id=settings.owner_id,
                    persona_id=persona_id,
                )
            )
            if not directory.exists():
                LLMSlotStore.initialize(directory, subscription_id=settings.owner_id)
            else:
                LLMSlotStore(directory, subscription_id=settings.owner_id).request_id()
    finally:
        await engine.dispose()


def worker(
    store: PostgresChat,
    settings: ChatSettings,
    *,
    request_timeout_seconds: float = 4.0,
    emotion: EmotionEngine | None = None,
) -> ChatWorker:
    directory = settings.gateway_slot_directory
    provider = SmokeProvider()
    gateway = LLMGateway(
        provider,
        slot_store=LLMSlotStore(directory, subscription_id=settings.owner_id),
        timeout_seconds=request_timeout_seconds,
    )
    return ChatWorker(
        store, MainAgent(gateway, MODEL), settings.owner_id, emotion=emotion
    )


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
        dsn = settings.postgres_ref.read_text().strip()
        engine = create_engine(dsn, pool_size=8, pool_timeout=3.0, command_timeout=3.0)
        try:
            sessions = create_sessionmaker(engine)
            cipher = ChatCipher.read(
                settings.chat_keys_ref, settings.active_key_version
            )
            async with open_chat(settings) as (store, wakeup):
                notification_store = PostgresNotificationStore(sessions, cipher)
                app.state.chat = store
                app.state.diagnostics = store
                app.state.wakeup = wakeup
                app.state.emotion = EmotionEngine(PostgresEmotionStore(sessions))
                app.state.notification_store = notification_store
                app.state.notifications = NotificationService(notification_store)
                app.state.notification_policy_store = PostgresNotificationPolicyStore(
                    sessions
                )
                yield
        finally:
            await engine.dispose()

    return create_app(authorize=authorize, origin=origin, lifespan=lifespan)


def read_settings() -> ChatSettings:
    return ChatSettings.read(Path(os.environ["PDA_CONFIG_FILE"]))


def compose_app() -> FastAPI:
    settings = read_settings()
    if settings.owner_ref is None or settings.origin is None:
        raise RuntimeError("chat fixture config requires owner_ref and origin")
    app = fixture_app(
        settings,
        settings.owner_ref.read_text().strip(),
        settings.origin,
    )
    web = Path("/app/web")
    if web.is_dir():
        install_pwa_static_routes(app, dist_path=web, models_path=web / "models")
    return app


async def run_worker() -> None:
    settings = read_settings()
    dsn = settings.postgres_ref.read_text().strip()
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        emotion = EmotionEngine(PostgresEmotionStore(sessions))
        async with open_chat(settings) as (store, wakeup):
            await worker(store, settings, emotion=emotion).run(wakeup)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    import sys

    asyncio.run(seed(read_settings()) if sys.argv[1:] == ["seed"] else run_worker())
