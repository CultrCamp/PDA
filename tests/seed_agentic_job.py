"""Seed one paused agentic task job into a real E2E server database."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select

from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.install_config import load_install_config
from pda_persistence.jobs import PostgresJobRepository
from pda_persistence.schema import owner
from pda_scheduler import JobConflict, NewJob, Priority, PriorityJobScheduler


async def _resolve_owner(dsn: str) -> UUID | None:
    engine = create_engine(
        dsn, pool_size=1, pool_timeout=5.0, command_timeout=5.0
    )
    try:
        sessions = create_sessionmaker(engine)
        async with sessions() as session:
            return (
                await session.execute(select(owner.c.id).limit(1))
            ).scalar_one_or_none()
    finally:
        await engine.dispose()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python tests/seed_agentic_job.py <workdir>", file=sys.stderr)
        return 2
    config_path = Path(argv[1]) / "config.yaml"
    config = load_install_config(config_path)
    dsn = config.server.postgres_dsn
    owner_id = asyncio.run(_resolve_owner(dsn))
    if owner_id is None:
        print("owner_missing", file=sys.stderr)
        return 1

    repo_engine = create_engine(
        dsn, pool_size=2, pool_timeout=5.0, command_timeout=5.0
    )
    repo_sessions = create_sessionmaker(repo_engine)
    repository = PostgresJobRepository(
        repo_sessions, owner_id=owner_id, dispose_engine=repo_engine
    )
    scheduler = PriorityJobScheduler(repository)
    try:
        result = scheduler.enqueue(
            NewJob(
                kind="agentic.task",
                idempotency_key=f"e2e:{uuid4()}",
                priority=Priority.P2,
            )
        )
        job_id = result.job.id
        try:
            scheduler.pause_queued(owner_id, job_id)
        except JobConflict:
            # The worker may claim the job before this best-effort pause.
            pass
        print(f"job_id={job_id}", flush=True)
        return 0
    finally:
        scheduler.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
