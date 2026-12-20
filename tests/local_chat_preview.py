"""Loopback-only browser fixture. All conversations disappear on server reload."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from runpy import run_path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request, Response

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_persistence.chat import (
    CHAT_EVENT,
    ChatCapacity,
    ChatConflict,
    ChatEvent,
    ChatMissing,
    ChatRole,
    Conversation,
    EventType,
    Message,
    Turn,
    TurnState,
)
from pda_providers.llm import LLMProviderError

ORIGIN = "http://localhost:5173"
COOKIE = "pda_mock_session"
SESSION_SECONDS = 3600


class PreviewChat:
    def __init__(self, agent: MainAgent, *, owner_id: UUID | None = None) -> None:
        self.owner_id = owner_id or uuid4()
        self._conversation = Conversation(
            id=uuid4(),
            persona_id=uuid4(),
            persona_name="Main",
            created_at=datetime.now(UTC),
            version=1,
            mock_preview=True,
        )
        self._agent = agent
        self._turns: dict[UUID, Turn] = {}
        self._inputs: dict[UUID, str] = {}
        self._admitted: dict[UUID, UUID] = {}
        self._stopping: set[UUID] = set()
        self._messages: list[Message] = []
        self._outbox: list[ChatEvent] = []
        self._queue: asyncio.Queue[UUID] = asyncio.Queue(maxsize=16)

    async def active(self, owner_id: UUID) -> Conversation:
        if owner_id != self.owner_id:
            raise ChatMissing
        return self._conversation

    async def messages(self, owner_id: UUID, after: int, limit: int) -> list[Message]:
        await self.active(owner_id)
        return [
            message.model_copy(update={"state": self._turns[message.turn_id].state})
            for message in self._messages[after : after + limit]
        ]

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        await self.active(owner_id)
        return self._outbox[after : after + limit]

    async def submit(
        self, owner_id: UUID, key: UUID, text: str, trace_id: UUID
    ) -> Turn:
        conversation = await self.active(owner_id)
        previous = self._admitted.get(key)
        if previous is not None:
            if self._inputs[previous] != text:
                raise ChatConflict
            return self._turns[previous]
        if self._queue.full():
            raise ChatCapacity
        turn = Turn(
            id=uuid4(),
            conversation_id=conversation.id,
            state="queued",
            trace_id=trace_id,
            version=1,
        )
        self._turns[turn.id] = turn
        self._inputs[turn.id] = text
        self._admitted[key] = turn.id
        self._add_message(turn, "user", text)
        self._add_event(turn, "chat.queued")
        self._queue.put_nowait(turn.id)
        return turn

    async def cancel(self, owner_id: UUID, turn_id: UUID) -> Turn:
        await self.active(owner_id)
        turn = self._turns.get(turn_id)
        if turn is None:
            raise ChatMissing
        if turn.state == "queued":
            return self._change(turn, "cancelled", "chat.cancelled")
        if turn.state == "running":
            self._stopping.add(turn_id)
        return turn

    def _add_message(self, turn: Turn, role: ChatRole, text: str) -> None:
        self._messages.append(
            Message(
                id=uuid4(),
                turn_id=turn.id,
                sequence=len(self._messages) + 1,
                role=role,
                text=text,
                state=turn.state,
                error_code=None,
                created_at=datetime.now(UTC),
                version=1,
            )
        )

    def _add_event(
        self,
        turn: Turn,
        kind: EventType,
        *,
        text: str | None = None,
        code: str | None = None,
    ) -> None:
        self._outbox.append(
            CHAT_EVENT.validate_python(
                {
                    "event_id": uuid4(),
                    "schema_version": 1,
                    "type": kind,
                    "occurred_at": datetime.now(UTC),
                    "trace_id": turn.trace_id,
                    "stream_id": turn.id,
                    "seq": len(self._outbox) + 1,
                    "payload": {"text": text}
                    if kind == "chat.delta"
                    else {"code": code}
                    if kind == "chat.failed"
                    else {},
                }
            )
        )

    def _change(self, turn: Turn, state: TurnState, kind: EventType) -> Turn:
        updated = turn.model_copy(update={"state": state, "version": turn.version + 1})
        self._turns[turn.id] = updated
        self._add_event(
            updated, kind, code="reply_failed" if kind == "chat.failed" else None
        )
        return updated

    async def run(self) -> None:
        while True:
            turn = self._turns[await self._queue.get()]
            if turn.state == "queued":
                await self._reply(turn)

    async def _reply(self, turn: Turn) -> None:
        turn = self._change(turn, "running", "chat.started")
        request_id = uuid4()
        history = [
            (message.role, message.text)
            for message in self._messages
            if self._turns[message.turn_id].state == "succeeded"
        ][-19:]
        history.append(("user", self._inputs[turn.id]))

        async def publish_delta(text: str) -> bool:
            if turn.id in self._stopping:
                return False
            self._add_event(turn, "chat.delta", text=text)
            return True

        try:
            reply = await self._agent.reply(
                request_id, 1, "concise and kind", history, publish_delta
            )
            if reply is None or turn.id in self._stopping:
                self._change(turn, "cancelled", "chat.cancelled")
            else:
                turn = self._change(turn, "succeeded", "chat.completed")
                self._add_message(turn, "assistant", reply)
        except LLMProviderError:
            self._change(turn, "failed", "chat.failed")
            await self._agent.gateway.confirm_termination(request_id)
        finally:
            self._stopping.discard(turn.id)


def _loopback(host: str) -> bool:
    with suppress(ValueError):
        return ip_address(host).is_loopback
    return False


def _check_loopback(request: Request) -> None:
    server = request.scope.get("server")
    if (
        request.client is None
        or not _loopback(request.client.host)
        or server is None
        or (server[0] != "localhost" and not _loopback(server[0]))
        or request.headers.get("host") != "localhost:5173"
    ):
        raise HTTPException(403)


def create_preview_app(api_factory: Callable[..., FastAPI]) -> FastAPI:
    fixture = run_path(str(Path(__file__).with_name("chat_fixture.py")))
    sessions: dict[str, float] = {}

    async def authorize(request: Request) -> UUID:
        _check_loopback(request)
        token = request.cookies.get(COOKIE, "")
        if sessions.get(token, 0) <= monotonic():
            raise HTTPException(401, headers={"X-PDA-Mock-Login": "1"})
        return request.app.state.chat.owner_id

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        sessions.clear()
        with TemporaryDirectory(prefix="pda-browser-preview-") as directory:
            provider = fixture["SmokeProvider"]()
            gateway = LLMGateway(
                provider,
                slot_store=LLMSlotStore.initialize(
                    Path(directory) / "slot", subscription_id=uuid4()
                ),
                timeout_seconds=4,
            )
            store = PreviewChat(MainAgent(gateway, fixture["MODEL"]))
            app.state.chat = store
            task = asyncio.create_task(store.run())
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = api_factory(authorize=authorize, origin=ORIGIN, lifespan=lifespan)

    @app.post("/api/v1/mock-login")
    async def login(request: Request, response: Response) -> dict[str, str]:
        _check_loopback(request)
        if request.headers.get("origin") != ORIGIN:
            raise HTTPException(403)
        now = monotonic()
        for token in list(sessions):
            if sessions[token] <= now:
                del sessions[token]
        if len(sessions) >= 8:
            del sessions[next(iter(sessions))]
        token = token_urlsafe(32)
        sessions[token] = now + SESSION_SECONDS
        response.set_cookie(
            COOKIE,
            token,
            max_age=SESSION_SECONDS,
            path="/api/v1",
            httponly=True,
            secure=True,
            samesite="strict",
        )
        return {"status": "ok"}

    return app
