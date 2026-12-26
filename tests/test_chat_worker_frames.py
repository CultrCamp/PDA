"""Chat turn frame binding, isolation and single-use context tests (FR-17, #34)."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_attachments import DEFAULT_LIMITS, UNTRUSTED_ATTACHMENT_NOTICE
from pda_memory import MemoryProposal, MemoryRole, MemorySource, MemoryTurnContext
from pda_persistence.chat import (
    ActiveSnapshot,
    ChatRole,
    EventType,
    Turn,
    TurnAttachment,
    WorkerStatus,
)
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.postgres import Claim, PostgresChat
from pda_providers.llm import LLMEvent, LLMRequest
from pda_providers.mock_llm import MockLLMProvider
from pda_worker import runtime as worker_runtime
from pda_worker.chat import ChatWorker
from pda_worker.runtime import DynamicAgentWorker


class _RecordingProvider(MockLLMProvider):
    request: LLMRequest | None = None

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.request = request
        async for event in super().stream(request):
            yield event


class _FakeStore:
    def __init__(
        self,
        *,
        claim: Claim,
        history: list[tuple[ChatRole, str]],
        attachments: list[TurnAttachment] | None = None,
    ) -> None:
        self._claim = claim
        self._history = history
        self._attachments = attachments or []
        self.finished: list[tuple[EventType, str | None, str | None]] = []

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        yield True

    async def record_worker_heartbeat(
        self, worker_id: UUID, status: WorkerStatus
    ) -> None:
        del worker_id, status

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        del owner_id, worker_id
        return self._claim

    async def context(self, claim: Claim) -> list[tuple[ChatRole, str]]:
        del claim
        return list(self._history)

    async def attachments_for_turn(self, claim: Claim) -> list[TurnAttachment]:
        del claim
        return list(self._attachments)

    async def delta(self, claim: Claim, text: str) -> bool:
        del claim
        return True

    async def voice(self, claim: Claim, text: str) -> bool:
        del claim
        return True

    async def renew_lease(self, claim: Claim) -> bool:
        del claim
        return False

    async def finish(
        self,
        claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
        parts: tuple[object, ...] = (),
    ) -> None:
        del claim, parts
        self.finished.append((event_type, reply, code))


class _MemoryRecorder:
    def __init__(self) -> None:
        self.proposals: list[Any] = []

    async def apply(self, owner_id: UUID, proposal: Any, **kwargs: Any):
        del owner_id, kwargs
        self.proposals.append(proposal)
        return SimpleNamespace(applied=True, reason="applied")


class _EchoRole(MemoryRole):
    def propose(self, context: MemoryTurnContext) -> list[MemoryProposal]:
        return [
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content=context.user_text,
                sources=(
                    MemorySource(
                        source_kind="conversation",
                        conversation_id=context.conversation_id,
                        turn_id=context.turn_id,
                        source_time=context.source_time,
                        citation_label="conversation turn",
                    ),
                ),
            )
        ]


def _claim(
    *,
    owner_id: UUID | None = None,
    conversation_id: UUID | None = None,
    idempotency_key: UUID | None = None,
) -> Claim:
    return Claim(
        Turn(
            id=uuid4(),
            conversation_id=conversation_id or uuid4(),
            state="running",
            trace_id=uuid4(),
            version=2,
        ),
        uuid4(),
        uuid4(),
        1,
        1,
        "concise",
        owner_id=owner_id,
        idempotency_key=idempotency_key,
    )


def _worker(
    tmp_path: Path,
    store: _FakeStore,
    *,
    owner_id: UUID,
    frame_context: Any = None,
    memory: Any = None,
    deltas: tuple[str, ...] = ("done",),
) -> tuple[ChatWorker, _RecordingProvider]:
    provider = _RecordingProvider(model="mock-text", deltas=deltas)
    slot = LLMSlotStore.initialize(
        tmp_path / f"slot-{uuid4()}", subscription_id=owner_id
    )
    gateway = LLMGateway(provider, slot_store=slot, timeout_seconds=2)
    worker = ChatWorker(
        cast(PostgresChat, store),
        MainAgent(gateway, "mock-text"),
        owner_id,
        frame_context=frame_context,
        memory=memory,
    )
    return worker, provider


def test_claim_has_optional_idempotency_key_and_ephemeral_claim_binds_it() -> None:
    assert _claim().idempotency_key is None

    async def exercise() -> None:
        store = EphemeralConversationStore()
        owner_id = uuid4()
        await store.start(
            owner_id,
            ActiveSnapshot(persona_id=uuid4(), persona_name="Main"),
        )
        key = uuid4()
        turn = await store.submit(owner_id, key, "temporary frame question", uuid4())
        claim = await store.claim(owner_id, uuid4())
        assert claim is not None
        assert claim.turn.id == turn.id
        assert claim.idempotency_key == key

    asyncio.run(exercise())


def test_worker_injects_single_use_frame_context_only_into_latest_user_message(
    tmp_path: Path,
) -> None:
    from pda_api.frames import FrameAnalysisStore

    owner_id = uuid4()
    conversation_id = uuid4()
    turn_key = uuid4()
    claim = _claim(
        owner_id=owner_id,
        conversation_id=conversation_id,
        idempotency_key=turn_key,
    )
    frame_store = FrameAnalysisStore(clock=lambda: 1000.0)
    frame_store.save(
        owner_id,
        conversation_id,
        turn_key,
        capture_session_id=uuid4(),
        text="Frame shows SECRET-42",
        model="vision-model",
    )
    calls: list[Claim] = []

    async def frame_context(c: Claim) -> tuple[str, str] | None:
        calls.append(c)
        if c.owner_id is None or c.idempotency_key is None:
            return None
        return frame_store.consume_for_turn(
            c.owner_id, c.turn.conversation_id, c.idempotency_key
        )

    store = _FakeStore(
        claim=claim,
        history=[
            ("user", "first question"),
            ("assistant", "first reply"),
            ("user", "What is on the screen?"),
        ],
    )
    memory = _MemoryRecorder()
    worker, provider = _worker(
        tmp_path,
        store,
        owner_id=owner_id,
        frame_context=frame_context,
        memory=memory,
    )
    worker._memory_role = _EchoRole()

    async def exercise() -> None:
        assert await worker.tick()

    asyncio.run(exercise())
    assert calls == [claim]
    assert provider.request is not None
    messages = provider.request.messages
    latest_user = messages[-1]
    assert latest_user.role == "user"
    assert latest_user.text.startswith("What is on the screen?\n\n")
    assert UNTRUSTED_ATTACHMENT_NOTICE in latest_user.text
    assert (
        'name="capture-frame" kind="image" mime="image/jpeg" source="vision"'
        in latest_user.text
    )
    assert "Frame shows SECRET-42" in latest_user.text
    assert all(
        "Frame shows SECRET-42" not in item.text for item in messages[:-1]
    )
    assert store.finished == [("chat.completed", "done", None)]
    # Memory extraction sees only the original user message.
    assert [proposal.content for proposal in memory.proposals] == [
        "What is on the screen?"
    ]
    # The frame analysis was consumed once.
    assert (
        frame_store.consume_for_turn(owner_id, conversation_id, turn_key) is None
    )

    # A second turn with the same binding no longer receives the frame text.
    store2 = _FakeStore(
        claim=claim,
        history=[("user", "What is on the screen?")],
    )
    worker2, provider2 = _worker(
        tmp_path, store2, owner_id=owner_id, frame_context=frame_context
    )

    async def second() -> None:
        assert await worker2.tick()

    asyncio.run(second())
    assert provider2.request is not None
    assert "Frame shows SECRET-42" not in provider2.request.messages[-1].text


def test_worker_uses_uploaded_frame_mime_in_attachment_context(
    tmp_path: Path,
) -> None:
    from pda_api.frames import FrameAnalysisStore

    owner_id = uuid4()
    conversation_id = uuid4()
    turn_key = uuid4()
    claim = _claim(
        owner_id=owner_id,
        conversation_id=conversation_id,
        idempotency_key=turn_key,
    )
    frame_store = FrameAnalysisStore(clock=lambda: 1000.0)
    frame_store.save(
        owner_id,
        conversation_id,
        turn_key,
        capture_session_id=uuid4(),
        text="Frame shows a WebP capture",
        model="vision-model",
        mime="image/webp",
    )

    async def frame_context(c: Claim) -> tuple[str, str] | None:
        if c.owner_id is None or c.idempotency_key is None:
            return None
        return frame_store.consume_for_turn(
            c.owner_id, c.turn.conversation_id, c.idempotency_key
        )

    store = _FakeStore(
        claim=claim, history=[("user", "What is in this frame?")]
    )
    worker, provider = _worker(
        tmp_path, store, owner_id=owner_id, frame_context=frame_context
    )
    asyncio.run(worker.tick())
    assert provider.request is not None
    latest_user = provider.request.messages[-1]
    assert latest_user.role == "user"
    assert (
        'name="capture-frame" kind="image" mime="image/webp" source="vision"'
        in latest_user.text
    )
    assert 'mime="image/jpeg"' not in latest_user.text
    assert "Frame shows a WebP capture" in latest_user.text
    assert store.finished == [("chat.completed", "done", None)]


def test_worker_combines_attachment_and_frame_context_and_caps_text(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    attachment = TurnAttachment(
        id=uuid4(),
        filename="notes.txt",
        kind="text",
        mime="text/plain",
        size=20,
        consent=True,
        derived_text="Attachment body 7",
    )
    claim = _claim(owner_id=owner_id, idempotency_key=uuid4())
    limit = DEFAULT_LIMITS.max_extracted_chars
    frame_text = "F" * (limit + 100)

    async def frame_context(_claim: Claim) -> str | None:
        return frame_text

    store = _FakeStore(
        claim=claim,
        history=[
            ("user", "Earlier question"),
            ("assistant", "Earlier answer"),
            ("user", "Describe both"),
        ],
        attachments=[attachment],
    )
    worker, provider = _worker(
        tmp_path, store, owner_id=owner_id, frame_context=frame_context
    )
    asyncio.run(worker.tick())
    assert provider.request is not None
    messages = provider.request.messages
    user_text = messages[-1].text
    assert 'name="notes.txt" kind="text"' in user_text
    assert "Attachment body 7" in user_text
    assert 'name="capture-frame" kind="image" mime="image/jpeg" source="vision"' in (
        user_text
    )
    assert "F" * limit in user_text
    assert "F" * (limit + 1) not in user_text
    assert all("Attachment body 7" not in item.text for item in messages[:-1])
    assert all("F" * 10 not in item.text for item in messages[:-1])


def test_worker_ignores_missing_empty_and_failing_frame_resolver(
    tmp_path: Path,
) -> None:
    async def empty(_claim: Claim) -> str | None:
        return "   "

    async def failing(_claim: Claim) -> str | None:
        raise RuntimeError("resolver exploded")

    async def missing(_claim: Claim) -> str | None:
        return None

    for resolver in (None, missing, empty, failing):
        owner_id = uuid4()
        claim = _claim(owner_id=owner_id, idempotency_key=uuid4())
        store = _FakeStore(
            claim=claim, history=[("user", "Plain question")]
        )
        worker, provider = _worker(
            tmp_path, store, owner_id=owner_id, frame_context=resolver
        )
        asyncio.run(worker.tick())
        assert provider.request is not None
        assert provider.request.messages[-1].text == "Plain question"
        assert store.finished == [("chat.completed", "done", None)]


def test_dynamic_agent_worker_passes_frame_context_to_chat_worker(
    tmp_path: Path, monkeypatch
) -> None:
    owner_id = uuid4()
    captured: dict[str, Any] = {}

    async def frame_context(claim: Claim) -> str | None:
        del claim
        return None

    class _FakeChatWorker:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            del args
            captured.update(kwargs)

        async def tick(self) -> bool:
            return False

    async def fake_bundle_builder(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        return SimpleNamespace(
            signature="bundle",
            router=SimpleNamespace(primary=SimpleNamespace(model="mock")),
            model="mock",
            slot_stores=(),
        )

    async def fake_vision(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(worker_runtime, "ChatWorker", _FakeChatWorker)
    monkeypatch.setattr(worker_runtime, "MainAgent", lambda *a, **k: object())
    monkeypatch.setattr(
        worker_runtime, "build_vision_from_provider_store", fake_vision
    )
    worker = DynamicAgentWorker(
        cast(Any, object()),
        cast(Any, object()),
        slot_root=tmp_path,
        bundle_builder=fake_bundle_builder,
        frame_context=frame_context,
    )
    asyncio.run(worker.tick_owner(owner_id))
    assert captured["frame_context"] is frame_context
