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
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import FastAPI, HTTPException, Request, Response

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_agent_runtime.reply_format import ReplyStreamParser
from pda_emotion import (
    EmotionEngine,
    EmotionRole,
    InMemoryEmotionStore,
    TurnEmotionContext,
)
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
from pda_providers.llm import LLMProviderError, classify_llm_error

ORIGIN = "http://localhost:5173"
COOKIE = "pda_mock_session"
SESSION_SECONDS = 3600


class PreviewChat:
    def __init__(
        self,
        agent: MainAgent,
        *,
        owner_id: UUID | None = None,
        emotion: EmotionEngine | None = None,
    ) -> None:
        self.owner_id = owner_id or uuid4()
        self._emotion = emotion
        self._emotion_role = EmotionRole()
        self._conversation = Conversation(
            id=uuid4(),
            persona_id=uuid4(),
            persona_name="Main",
            created_at=datetime.now(UTC),
            version=1,
            active=True,
            last_activity=datetime.now(UTC),
            message_count=0,
            preview=None,
        )
        self._archived: dict[UUID, tuple[Conversation, list[Message]]] = {}
        self._agent = agent
        self._turns: dict[UUID, Turn] = {}
        self._errors: dict[UUID, str | None] = {}
        self._inputs: dict[UUID, str] = {}
        self._admitted: dict[UUID, UUID] = {}
        self._stopping: set[UUID] = set()
        self._messages: list[Message] = []
        self._outbox: list[ChatEvent] = []
        self._queue: asyncio.Queue[UUID] = asyncio.Queue(maxsize=16)

    @property
    def persona_id(self) -> UUID:
        return self._conversation.persona_id

    def attach_emotion(self, emotion: EmotionEngine) -> None:
        self._emotion = emotion

    def seed_archived_conversation(
        self,
        *,
        created_at: datetime,
        pairs: list[tuple[str, str]],
        conversation_id: UUID | None = None,
    ) -> Conversation:
        conv_id = conversation_id or uuid4()
        messages: list[Message] = []
        seq = 0
        for idx, (user_text, assistant_text) in enumerate(pairs):
            turn_id = uuid4()
            turn_time = created_at
            seq += 1
            messages.append(
                Message(
                    id=uuid4(),
                    conversation_id=conv_id,
                    turn_id=turn_id,
                    sequence=seq,
                    role="user",
                    text=user_text,
                    state="succeeded",
                    error_code=None,
                    created_at=turn_time,
                    version=1,
                )
            )
            seq += 1
            messages.append(
                Message(
                    id=uuid4(),
                    conversation_id=conv_id,
                    turn_id=turn_id,
                    sequence=seq,
                    role="assistant",
                    text=assistant_text,
                    state="succeeded",
                    error_code=None,
                    created_at=turn_time,
                    version=1,
                )
            )
            del idx
        conv = Conversation(
            id=conv_id,
            persona_id=self._conversation.persona_id,
            persona_name=self._conversation.persona_name,
            created_at=created_at,
            version=1,
            active=False,
            last_activity=messages[-1].created_at if messages else created_at,
            message_count=len(messages),
            preview=pairs[-1][0][:120] if pairs else None,
        )
        self._archived[conv.id] = (conv, messages)
        return conv

    def _active_snapshot(self) -> Conversation:
        last_user = next(
            (m.text[:120] for m in reversed(self._messages) if m.role == "user"), None
        )
        return self._conversation.model_copy(
            update={
                "last_activity": (
                    self._messages[-1].created_at
                    if self._messages
                    else self._conversation.created_at
                ),
                "message_count": len(self._messages),
                "preview": last_user,
            }
        )

    async def active(self, owner_id: UUID) -> Conversation:
        if owner_id != self.owner_id:
            raise ChatMissing
        return self._active_snapshot()

    async def conversations(
        self, owner_id: UUID, limit: int, *, after: int = 0
    ) -> list[Conversation]:
        if owner_id != self.owner_id:
            raise ChatMissing
        items = [self._active_snapshot(), *(c for c, _ in self._archived.values())]
        items.sort(
            key=lambda c: (c.active, c.last_activity or c.created_at), reverse=True
        )
        return items[after : after + limit]

    async def conversation(self, owner_id: UUID, conversation_id: UUID) -> Conversation:
        if owner_id != self.owner_id:
            raise ChatMissing
        if conversation_id == self._conversation.id:
            return self._active_snapshot()
        entry = self._archived.get(conversation_id)
        if entry is None:
            raise ChatMissing
        return entry[0]

    async def messages(
        self,
        owner_id: UUID,
        after: int,
        limit: int,
        *,
        conversation_id: UUID | None = None,
        all_conversations: bool = False,
        query: str | None = None,
        from_at: datetime | None = None,
        to_at: datetime | None = None,
        to_before: datetime | None = None,
    ) -> list[Message]:
        await self.active(owner_id)
        active_items = [
            message.model_copy(
                update={
                    "conversation_id": self._conversation.id,
                    "state": self._turns[message.turn_id].state,
                    "error_code": self._errors.get(message.turn_id),
                }
            )
            for message in self._messages
        ]
        if all_conversations:
            items = list(active_items)
            for _conv, archived_msgs in self._archived.values():
                items.extend(archived_msgs)
            items.sort(key=lambda m: (m.created_at, m.sequence), reverse=True)
        elif conversation_id is not None and conversation_id != self._conversation.id:
            entry = self._archived.get(conversation_id)
            if entry is None:
                raise ChatMissing
            items = [m for m in entry[1] if m.sequence > after]
        else:
            items = [m for m in active_items if m.sequence > after]

        if query:
            needle = query.lower()
            items = [m for m in items if needle in m.text.lower()]
        if from_at is not None:
            items = [m for m in items if m.created_at >= from_at]
        if to_at is not None:
            items = [m for m in items if m.created_at <= to_at]
        if to_before is not None:
            items = [m for m in items if m.created_at < to_before]
        if all_conversations:
            return items[after : after + limit]
        return items[:limit]

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        await self.active(owner_id)
        return self._outbox[after : after + limit]

    async def submit(
        self,
        owner_id: UUID,
        key: UUID,
        text: str,
        trace_id: UUID,
        *,
        attachment_ids: tuple[UUID, ...] = (),
    ) -> Turn:
        del attachment_ids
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
                conversation_id=self._conversation.id,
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
                    if kind in {"chat.delta", "chat.voice"}
                    else {"code": code}
                    if kind == "chat.failed"
                    else {},
                }
            )
        )

    def _change(
        self,
        turn: Turn,
        state: TurnState,
        kind: EventType,
        *,
        code: str | None = None,
    ) -> Turn:
        updated = turn.model_copy(update={"state": state, "version": turn.version + 1})
        self._turns[turn.id] = updated
        if kind == "chat.failed":
            self._errors[turn.id] = code or "reply_failed"
        self._add_event(
            updated,
            kind,
            code=self._errors[turn.id] if kind == "chat.failed" else None,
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

        parser = ReplyStreamParser()

        async def publish_delta(text: str) -> bool:
            if turn.id in self._stopping:
                return False
            for delta in parser.feed(text):
                self._add_event(
                    turn,
                    "chat.delta" if delta.field == "chat" else "chat.voice",
                    text=delta.text,
                )
            return True

        try:
            raw = await self._agent.reply(
                request_id, 1, "concise and kind", history, publish_delta
            )
            if raw is None or turn.id in self._stopping:
                self._change(turn, "cancelled", "chat.cancelled")
            else:
                finish = parser.finish()
                for delta in finish.deltas:
                    self._add_event(
                        turn,
                        "chat.delta" if delta.field == "chat" else "chat.voice",
                        text=delta.text,
                    )
                reply = finish.content.chat
                turn = self._change(turn, "succeeded", "chat.completed")
                self._add_message(turn, "assistant", reply)
                await self._apply_emotion(turn, history, reply)
        except LLMProviderError as exc:
            _, classified = classify_llm_error(exc)
            self._change(
                turn,
                "failed",
                "chat.failed",
                code="reply_failed" if classified == "provider_error" else classified,
            )
            await self._agent.gateway.confirm_termination(request_id)
        finally:
            self._stopping.discard(turn.id)

    async def _apply_emotion(
        self,
        turn: Turn,
        history: list[tuple[ChatRole, str]],
        reply: str,
    ) -> None:
        if self._emotion is None:
            return
        user_text = next(
            (text for role, text in reversed(history) if role == "user"), ""
        )
        proposal = self._emotion_role.propose(
            TurnEmotionContext(user_text=user_text, assistant_text=reply)
        )
        event_id = uuid5(NAMESPACE_URL, f"pda:emotion:{turn.id}")
        with suppress(Exception):
            await self._emotion.apply(
                self._conversation.persona_id,
                event_id,
                proposal,
                source="emotion_role",
                context_ref=turn.id,
            )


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
            emotion_store = InMemoryEmotionStore(persona_id=store.persona_id)
            emotion_store.set_persona(store.owner_id, store.persona_id)
            emotion_engine = EmotionEngine(emotion_store)
            store.attach_emotion(emotion_engine)
            app.state.chat = store
            app.state.emotion = emotion_engine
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
