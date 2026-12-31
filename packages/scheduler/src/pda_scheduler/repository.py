"""Repository contract for durable scheduler state."""

from __future__ import annotations

from collections.abc import Collection
from contextlib import AbstractContextManager
from typing import Protocol

from pda_scheduler.model import (
    InboxKey,
    InMemoryOutboxEvent,
    Job,
    JobState,
)


class JobRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def get(self, job_id: str) -> Job | None: ...

    def find_by_idempotency_key(self, key: str) -> Job | None: ...

    def put(self, job: Job, /) -> Job: ...

    def list_jobs(
        self,
        states: Collection[JobState] | None = None,
        *,
        for_update: bool = False,
        kinds: Collection[str] | None = None,
    ) -> list[Job]: ...

    def counts(self) -> dict[JobState, int]: ...

    def next_sequence(self) -> int: ...

    def append_outbox(self, event: InMemoryOutboxEvent) -> None: ...

    def outbox(self) -> tuple[InMemoryOutboxEvent, ...]: ...

    def consume_inbox(self, key: InboxKey) -> bool: ...

    def inbox_consumed(self, key: InboxKey) -> bool: ...

    def close(self) -> None: ...
