"""Durable LLM slot reconciliation for expired scheduler leases (issue #30)."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Protocol
from uuid import UUID

from pda_agent_runtime.llm_slot import LLMSlotUnavailable, SlotState
from pda_scheduler import (
    JobMissing,
    JobState,
    JobUnavailable,
    PriorityJobScheduler,
    ReconcileReport,
)

logger = logging.getLogger(__name__)


class SlotInspector(Protocol):
    def inspect(self) -> SlotState: ...


type SlotStoreCollection = (
    Iterable[SlotInspector] | Mapping[UUID, SlotInspector]
)


class SlotReconciler:
    """Reconcile expired job leases against durable provider slot state.

    Unknown or active slots keep their request ID blocked: the corresponding
    expired job moves to ``cancel_pending`` instead of being retried or
    reclaimed. The reconciler never calls ``operator_release`` automatically.
    ``cancel_pending`` jobs are only finalized to ``cancelled`` while their
    request is not blocked by an unknown/active slot.
    """

    def __init__(
        self,
        scheduler: PriorityJobScheduler,
        slot_stores: SlotStoreCollection = (),
    ) -> None:
        self._scheduler = scheduler
        if isinstance(slot_stores, Mapping):
            self._slot_stores: tuple[SlotInspector, ...] = tuple(
                slot_stores.values()
            )
        else:
            self._slot_stores = tuple(slot_stores)

    def blocked_request_ids(self) -> frozenset[str]:
        blocked: set[str] = set()
        for store in self._slot_stores:
            try:
                state = store.inspect()
            except LLMSlotUnavailable:
                logger.warning("slot_reconcile_inspect_unavailable")
                continue
            if (
                state.lifecycle_state in {"unknown", "active"}
                and state.request_id is not None
            ):
                blocked.add(str(state.request_id))
        return frozenset(blocked)

    def reconcile(self, *, now: datetime | None = None) -> ReconcileReport:
        blocked = self.blocked_request_ids()
        report = self._scheduler.recover_expired(
            now=now, blocked_request_ids=blocked
        )
        with self._scheduler.repository.transaction():
            pending = self._scheduler.repository.list_jobs(
                states=(JobState.CANCEL_PENDING,)
            )
        for job in pending:
            if job.request_id is not None and job.request_id in blocked:
                continue
            try:
                self._scheduler.release_cancel_pending(job.id, now=now)
            except (JobMissing, JobUnavailable) as error:
                logger.warning(
                    "slot_reconcile_release_skipped job_id=%s reason=%s",
                    job.id,
                    type(error).__name__,
                )
        return report


__all__ = ["SlotInspector", "SlotReconciler", "SlotStoreCollection"]
