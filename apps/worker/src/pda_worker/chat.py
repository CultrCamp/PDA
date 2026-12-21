import asyncio
import logging
import math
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
        *,
        lease_renew_interval_seconds: float = 2.0,
    ) -> None:
        self._store = store
        self._main = main
        self._owner_id = owner_id
        self._worker_id = uuid4()
        if (
            not math.isfinite(lease_renew_interval_seconds)
            or not 0 < lease_renew_interval_seconds <= 2
        ):
            raise ValueError("Lease renewal interval must be in (0, 2] seconds")
        self._lease_renew_interval_seconds = lease_renew_interval_seconds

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
        try:
            reply = await self._maintained_reply(claim)
            # The renewal task is stopped before finalization. Refresh once more
            # so finish has a full lease and cannot race a background renewal.
            await self._renew_lease(claim)
            if reply is None:
                await self._store.finish(claim, "chat.cancelled")
            else:
                await self._store.finish(claim, "chat.completed", reply=reply)
        except (LLMProviderError, LLMGatewayBusy, ValueError) as exc:
            code = (
                "provider_busy" if isinstance(exc, LLMGatewayBusy) else "reply_failed"
            )
            logging.getLogger(__name__).warning(
                "chat_failed code=%s trace_id=%s job_id=%s request_id=%s",
                code,
                claim.turn.trace_id,
                claim.turn.id,
                claim.request_id,
            )
            try:
                await self._renew_lease(claim)
            except ChatUnavailable:
                # Lease refresh failure must not skip the failure record.
                # finish() still fences on the persisted lease/owner and raises
                # ChatUnavailable if ownership is really lost (fail-closed).
                pass
            await self._store.finish(claim, "chat.failed", code=code)

    async def _renew_lease(self, claim: Claim) -> bool:
        try:
            async with asyncio.timeout(2):
                return await self._store.renew_lease(claim)
        except TimeoutError as exc:
            raise ChatUnavailable from exc

    async def _maintained_reply(self, claim: Claim) -> str | None:
        async def publish_delta(text: str) -> bool:
            return await self._store.delta(claim, text)

        async def reply() -> str | None:
            history = await self._store.context(claim)
            return await self._main.reply(
                claim.request_id, claim.core_version, claim.tone, history, publish_delta
            )

        async def renew() -> None:
            while True:
                await asyncio.sleep(self._lease_renew_interval_seconds)
                if await self._renew_lease(claim):
                    await self._main.gateway.cancel_active(claim.request_id)

        work = asyncio.create_task(reply())
        renewal = asyncio.create_task(renew())
        try:
            done, _ = await asyncio.wait(
                (work, renewal), return_when=asyncio.FIRST_COMPLETED
            )
            if renewal in done:
                await renewal
            return await work
        finally:
            work.cancel()
            renewal.cancel()
            # Cleanup also closes a cancelled upstream stream. Gateway alone
            # records its termination/unknown state; this never frees its slot.
            await asyncio.gather(work, renewal, return_exceptions=True)
