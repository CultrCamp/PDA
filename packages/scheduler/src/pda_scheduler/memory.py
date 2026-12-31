"""In-memory scheduler repository for tests and single-process workers."""

from __future__ import annotations

import copy
from collections.abc import Collection, Generator
from contextlib import contextmanager
from dataclasses import replace
from threading import RLock

from pda_scheduler.model import (
    InboxKey,
    InMemoryOutboxEvent,
    Job,
    JobConflict,
    JobState,
)


class InMemoryJobRepository:
    def __init__(self) -> None:
        self._lock = RLock()
        self._jobs: dict[str, Job] = {}
        self._idempotency: dict[str, str] = {}
        self._inbox: set[InboxKey] = set()
        self._outbox: list[InMemoryOutboxEvent] = []
        self._sequence = 0

    @contextmanager
    def transaction(self) -> Generator[None]:
        with self._lock:
            yield

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return copy.deepcopy(job) if job is not None else None

    def find_by_idempotency_key(self, key: str) -> Job | None:
        with self._lock:
            job_id = self._idempotency.get(key)
            if job_id is None:
                return None
            return self.get(job_id)

    def put(self, job: Job) -> Job:
        with self._lock:
            existing_id = self._idempotency.get(job.idempotency_key)
            if existing_id is not None and existing_id != job.id:
                raise JobConflict("idempotency key already belongs to another job")
            existing = self._jobs.get(job.id)
            if existing is not None:
                if existing.version != job.version:
                    raise JobConflict("stale job version")
                stored = replace(job, version=existing.version + 1)
            else:
                stored = replace(job, version=1)
            self._jobs[job.id] = copy.deepcopy(stored)
            self._idempotency[job.idempotency_key] = job.id
            return copy.deepcopy(stored)

    def list_jobs(
        self,
        states: Collection[JobState] | None = None,
        *,
        for_update: bool = False,
        kinds: Collection[str] | None = None,
    ) -> list[Job]:
        del for_update
        with self._lock:
            selected = set(states) if states is not None else None
            selected_kinds = set(kinds) if kinds is not None else None
            jobs = [
                job
                for job in self._jobs.values()
                if (selected is None or job.state in selected)
                and (selected_kinds is None or job.kind in selected_kinds)
            ]
            jobs.sort(key=lambda job: job.sequence)
            return [copy.deepcopy(job) for job in jobs]

    def counts(self) -> dict[JobState, int]:
        with self._lock:
            result = {state: 0 for state in JobState}
            for job in self._jobs.values():
                result[job.state] += 1
            return result

    def next_sequence(self) -> int:
        with self._lock:
            self._sequence += 1
            return self._sequence

    def append_outbox(self, event: InMemoryOutboxEvent) -> None:
        with self._lock:
            self._outbox.append(copy.deepcopy(event))

    def outbox(self) -> tuple[InMemoryOutboxEvent, ...]:
        with self._lock:
            return tuple(copy.deepcopy(event) for event in self._outbox)

    def consume_inbox(self, key: InboxKey) -> bool:
        with self._lock:
            if key in self._inbox:
                return False
            self._inbox.add(key)
            return True

    def inbox_consumed(self, key: InboxKey) -> bool:
        with self._lock:
            return key in self._inbox

    def close(self) -> None:
        with self._lock:
            self._jobs.clear()
            self._idempotency.clear()
            self._inbox.clear()
            self._outbox.clear()
