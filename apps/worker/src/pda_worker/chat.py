import logging
from uuid import UUID, uuid4

from pda_agent_runtime.llm_gateway import LLMGatewayBusy
from pda_agent_runtime.main_agent import MainAgent
from pda_persistence.chat import ChatUnavailable
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.resources import Wakeup
from pda_providers.llm import LLMProviderError


class ChatWorker:
    def __init__(
        self,
        store: PostgresChat,
        main: MainAgent,
        owner_id: UUID,
    ) -> None:
        self._store = store
        self._main = main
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
                    await self._store.record_worker_heartbeat(
                        self._worker_id, "blocked"
                    )
                    return False
            await self._store.record_worker_heartbeat(self._worker_id, "ready")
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
        async def publish_delta(text: str) -> bool:
            return await self._store.delta(claim, text)

        try:
            history = await self._store.context(claim)
            reply = await self._main.reply(
                claim.request_id, claim.core_version, claim.tone, history, publish_delta
            )
            if reply is None:
                await self._store.finish(claim, "chat.cancelled")
            else:
                await self._store.finish(claim, "chat.completed", reply=reply)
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
