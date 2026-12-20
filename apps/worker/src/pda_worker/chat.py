import logging
from contextlib import aclosing
from uuid import UUID, uuid4

from pda_agent_runtime.llm_gateway import LLMGatewayBusy
from pda_agent_runtime.main_agent import MainAgent
from pda_persistence.chat import ChatUnavailable
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.resources import Wakeup
from pda_providers.llm import (
    LLMCompleted,
    LLMProvider,
    LLMProviderError,
    LLMRequestCancelled,
    LLMTextDelta,
)


class ChatWorker:
    def __init__(
        self,
        store: PostgresChat,
        main: MainAgent,
        provider: LLMProvider,
        owner_id: UUID,
    ) -> None:
        self._store = store
        self._main = main
        self._provider = provider
        self._owner_id = owner_id
        self._worker_id = uuid4()

    async def tick(self) -> bool:
        async with self._store.worker_lock() as acquired:
            if not acquired:
                return False
            previous = self._main.gateway.active_request_id
            if previous is not None:
                await self._main.gateway.confirm_termination(previous)
                if self._main.gateway.active_request_id is not None:
                    return False
            claim = await self._store.claim(self._owner_id, self._worker_id)
            if claim is None:
                return False
            await self._process(claim)
            return True

    async def run(self, wakeup: Wakeup) -> None:
        while True:
            try:
                if await self.tick():
                    continue
            except ChatUnavailable:
                logging.getLogger(__name__).warning("chat_worker_storage_unavailable")
            await wakeup.wait()

    async def _process(self, claim: Claim) -> None:
        parts: list[str] = []
        received_length = 0
        try:
            history = await self._store.context(claim)
            async with aclosing(
                self._main.stream(
                    claim.request_id, claim.core_version, claim.tone, history
                )
            ) as stream:
                async for event in stream:
                    if isinstance(event, LLMTextDelta):
                        received_length += len(event.text)
                        if received_length > 16000:
                            raise LLMProviderError(
                                "Reply exceeds the text profile limit"
                            )
                        if await self._store.delta(claim, event.text):
                            parts.append(event.text)
                        else:
                            await self._provider.cancel(claim.request_id)
                    elif isinstance(event, LLMCompleted):
                        reply = "".join(parts)
                        if not reply.strip():
                            raise LLMProviderError("Reply did not contain text")
                        await self._store.finish(claim, "chat.completed", reply=reply)
                        return
            raise LLMProviderError("Reply ended before completion")
        except LLMRequestCancelled:
            await self._store.finish(claim, "chat.cancelled")
        except (LLMProviderError, LLMGatewayBusy, ValueError) as exc:
            code = (
                "provider_busy" if isinstance(exc, LLMGatewayBusy) else "reply_failed"
            )
            await self._store.finish(claim, "chat.failed", code=code)
            logging.getLogger(__name__).warning(
                "chat_failed code=%s trace_id=%s job_id=%s request_id=%s",
                code,
                claim.turn.trace_id,
                claim.turn.id,
                claim.request_id,
            )
