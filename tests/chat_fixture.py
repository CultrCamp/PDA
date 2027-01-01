"""Synthetic-only entry points for isolated Compose and integration tests."""

import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
BACKUP_PROMPT = "지난주 서버 백업 상태 알려줘"
BACKUP_REPLY = "지난주 백업은 정상 완료되었고 체크섬도 일치했습니다."
PROVIDER_MODELS = (
    "synthetic-chat",
    "synthetic-vision",
    "compat-gpt-mini",
    "compat-llama-70b",
)


def scenario_deltas(scenario: str) -> tuple[str, ...]:
    if scenario == "/math":
        return (
            "리만 제타 함수는 ",
            "$\\zeta(s)=\\sum_{n=1}^{\\infty} n^{-s}$",
            " 로 정의됩니다. ",
            "$$\\zeta(2)=\\frac{\\pi^2}{6}$$",
            " 로 알려져 있습니다.",
        )
    if scenario == "/markdown":
        reply = (
            "# 점검 결과\n\n"
            "## 요약\n"
            "- **굵게** 항목과 `인라인 코드`\n"
            "- 두 번째 항목\n"
            "  - 중첩 항목\n\n"
            "---\n\n"
            "| 항목 | 값 | 상태 | 비고 | 담당 | 주기 | 경로 |\n"
            "| --- | ---: | --- | --- | --- | --- | --- |\n"
            "| CPU | 12% | 정상 | 부하 낮음 | infra | 매일 | /srv/storage |\n"
            "| 메모리 | 48% | 정상 | 여유 충분 | infra | 매일 | /srv/storage |\n"
            "| 디스크 | 71% | 주의 | 정리 필요 | storage | 주간 | /srv/storage |\n\n"
            "```python\n"
            "def scrub_status(name: str) -> str:\n"
            '    return f"{name}: ok"\n'
            "```\n\n"
            "```mermaid\n"
            "flowchart LR\n"
            "  A[수집] --> B[검증] --> C[저장] --> D[백업] --> E[모니터링] --> F[알림]\n"
            "```\n"
        )
        split = len(reply) // 2
        return (reply[:split], reply[split:])
    if scenario == "/slow":
        return ("응답 중… ",) * 18
    if scenario == "/delayed":
        return ("지연 응답입니다.",)
    if scenario == "/widget":
        return (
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
    if scenario == "/widget-single":
        return (
            '{"version":1,"chat":"단일 위젯 응답","voice":"단일 위젯 응답","parts":[',
            '{"type":"text","text":"단일 위젯 응답"},',
            (
                '{"type":"widget","mode":"generated","template":'
                '"<p class=\\"single-widget\\">{{ value }}</p>",'
                '"data":{"value":"단일 위젯 데이터"}}]}'
            ),
        )
    if scenario == "/widget-legacy":
        return (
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
    if scenario == "/widget-slow":
        slow_chunks = ("느린 위젯 응답 ",) * 18
        slow_text = "".join(slow_chunks)
        # Streams a slow JSON envelope containing a widget part; the server emits
        # the widget only on successful completion, never for a cancelled turn.
        return (
            '{"version":1,"parts":[',
            (
                '{"type":"widget","mode":"generated","template":'
                '"<p class=\\"slow-widget\\">{{ value }}</p>",'
                '"data":{"value":"느린 위젯 데이터"}},'
            ),
            f'{{"type":"text","text":"{slow_text}"}}],',
            '"chat":"',
            *slow_chunks,
            f'","voice":"{slow_text}"}}',
        )
    if scenario == BACKUP_PROMPT:
        return (BACKUP_REPLY,)
    return ("모의 응답입니다. ", "메시지를 받았어요.")


class SmokeProvider:
    def __init__(self) -> None:
        self._requests: dict[UUID, MockLLMProvider] = {}

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        scenario = request.messages[-1].text
        if scenario == "/delayed":
            await asyncio.sleep(1.5)
        deltas = scenario_deltas(scenario)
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
            self._requests.pop(request.request_id, None)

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


class _ProviderHandler(BaseHTTPRequestHandler):
    """Loopback OpenAI-compatible provider for browser E2E scripted scenarios."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length > 0 else b""

    def do_GET(self) -> None:
        if self.path == "/v1/models":
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {"id": model, "object": "model"} for model in PROVIDER_MODELS
                    ],
                },
            )
            return
        self._send_json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        raw = self._read_body()
        if self.path == "/v1/chat/completions":
            self._chat_completions(raw)
            return
        if self.path == "/v1/audio/transcriptions":
            self._send_json(200, {"text": "합성 음성 입력"})
            return
        if self.path == "/v1/audio/speech":
            body = b"\x01\x00" * 2400
            self.send_response(200)
            self.send_header("Content-Type", "audio/pcm")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/v1/decisions" or self.path.startswith("/v1/decisions"):
            self._send_json(200, {"decision": "allow"})
            return
        self._send_json(404, {"error": {"message": "not found"}})

    def _chat_completions(self, raw: bytes) -> None:
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send_json(400, {"error": {"message": "invalid json"}})
            return
        messages = payload.get("messages") if isinstance(payload, dict) else None
        scenario = ""
        if isinstance(messages, list):
            for message in reversed(messages):
                if isinstance(message, dict) and message.get("role") == "user":
                    content = message.get("content")
                    if isinstance(content, str):
                        scenario = content
                        break
        if BACKUP_PROMPT in scenario:
            scenario = BACKUP_PROMPT
        if scenario == "/fail":
            self._send_json(
                429,
                {"error": {"code": "rate_limit_exceeded", "message": "rate limited"}},
            )
            return
        if scenario == "/delayed":
            time.sleep(1.5)
        deltas = scenario_deltas(scenario)
        model = payload.get("model") if isinstance(payload, dict) else None
        model_name = model if isinstance(model, str) else "synthetic-chat"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        try:
            for delta in deltas:
                chunk = {
                    "id": "chatcmpl-chat-fixture",
                    "object": "chat.completion.chunk",
                    "model": model_name,
                    "choices": [
                        {"index": 0, "delta": {"content": delta}, "finish_reason": None}
                    ],
                }
                self.wfile.write(
                    ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode(
                        "utf-8"
                    )
                )
                self.wfile.flush()
                time.sleep(0.13)
            final = {
                "id": "chatcmpl-chat-fixture",
                "object": "chat.completion.chunk",
                "model": model_name,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            self.wfile.write(
                ("data: " + json.dumps(final, ensure_ascii=False) + "\n\n").encode(
                    "utf-8"
                )
            )
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except BrokenPipeError, ConnectionResetError, OSError:
            return


def run_provider_server() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
    server.daemon_threads = True
    port = int(server.server_address[1])
    print(f"chat_fixture_provider=http://127.0.0.1:{port}/v1", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    if sys.argv[1:] == ["seed"]:
        asyncio.run(seed(read_settings()))
    elif sys.argv[1:] == ["provider"]:
        run_provider_server()
    else:
        asyncio.run(run_worker())
