"""CLI migration for attachment blobs between PostgreSQL and FileStorageProvider.

Forward mode copies legacy database-only ciphertext into the configured
provider (``system_file_io`` or ``s3_compatible``). Reverse mode copies
provider-backed ciphertext back into ``attachment_blob.content_cipher`` so the
0049 downgrade guard can pass. Both modes are idempotent, use keyset cursor
pagination and never log secrets, paths, filenames, plaintext or ciphertext.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pda_file_storage import FileStorageProvider, build_file_storage_provider
from pda_persistence.attachments import (
    BACKFILL_BATCH_SIZE,
    RowMigrationOutcome,
    migrate_legacy_blob_row,
    restore_provider_blob_row,
)
from pda_persistence.db import (
    create_null_pool_engine,
    create_sessionmaker,
)
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    load_install_config,
    resolve_config_path,
)
from pda_persistence.schema import attachment_blob

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _Summary:
    mode: str
    dry_run: bool
    adapter_type: str | None = None
    batches: int = 0
    eligible: int = 0
    copied: int = 0
    skipped: int = 0
    failed: int = 0
    retried: int = 0
    blocking: int = 0
    code: str = "ok"


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a non-negative integer") from None
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return parsed


def _non_negative_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "must be a non-negative finite number"
        ) from None
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("must be a non-negative finite number")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pda_attachment_migration")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--mode", choices=("forward", "reverse"), default="forward")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--batch-size", type=_positive_int, default=BACKFILL_BATCH_SIZE)
    parser.add_argument("--max-retries", type=_non_negative_int, default=3)
    parser.add_argument("--retry-delay-seconds", type=_non_negative_float, default=0.5)
    return parser


def _summary_payload(summary: _Summary) -> dict[str, object]:
    return {
        "mode": summary.mode,
        "dry_run": summary.dry_run,
        "adapter_type": summary.adapter_type,
        "batches": summary.batches,
        "eligible": summary.eligible,
        "copied": summary.copied,
        "skipped": summary.skipped,
        "failed": summary.failed,
        "retried": summary.retried,
        "blocking": summary.blocking,
        "code": summary.code,
    }


def _print_summary(summary: _Summary) -> None:
    print(json.dumps(_summary_payload(summary), separators=(",", ":")))


def _record_outcome(summary: _Summary, outcome: RowMigrationOutcome) -> None:
    summary.retried += outcome.retries
    if outcome.outcome == "migrated":
        summary.copied += 1
    elif outcome.outcome == "skipped":
        summary.skipped += 1
    else:
        summary.failed += 1


def _cursor_condition(
    cursor: tuple[datetime, UUID] | None,
) -> list:
    if cursor is None:
        return []
    created_at, ref = cursor
    return [
        or_(
            attachment_blob.c.created_at > created_at,
            and_(
                attachment_blob.c.created_at == created_at,
                attachment_blob.c.ref > ref,
            ),
        )
    ]


async def _run_forward(
    sessions: async_sessionmaker[AsyncSession],
    provider: FileStorageProvider,
    *,
    dry_run: bool,
    batch_size: int,
    max_retries: int,
    retry_delay_seconds: float,
    summary: _Summary,
) -> None:
    async with sessions() as session:
        mismatch = await session.scalar(
            select(
                exists().where(
                    attachment_blob.c.storage_adapter == provider.adapter_type,
                    attachment_blob.c.storage_fingerprint.is_not(None),
                    attachment_blob.c.storage_fingerprint != provider.fingerprint,
                )
            )
        )
    if mismatch:
        logger.error(
            "attachment_migration_fingerprint_mismatch adapter=%s",
            provider.adapter_type,
        )
        summary.code = "storage_fingerprint_mismatch"
        return
    cursor: tuple[datetime, UUID] | None = None
    while True:
        conditions = [
            attachment_blob.c.content_cipher.is_not(None),
            attachment_blob.c.storage_adapter.is_(None),
            attachment_blob.c.storage_key.is_(None),
            attachment_blob.c.storage_fingerprint.is_(None),
            attachment_blob.c.storage_state == "stored",
            *_cursor_condition(cursor),
        ]
        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(
                            attachment_blob.c.ref,
                            attachment_blob.c.owner_id,
                            attachment_blob.c.created_at,
                        )
                        .where(*conditions)
                        .order_by(attachment_blob.c.created_at, attachment_blob.c.ref)
                        .limit(batch_size)
                    )
                )
                .mappings()
                .all()
            )
        batch = [dict(row) for row in rows]
        if not batch:
            break
        summary.batches += 1
        summary.eligible += len(batch)
        if not dry_run:
            for row in batch:
                outcome = await migrate_legacy_blob_row(
                    sessions,
                    provider,
                    ref=row["ref"],
                    owner_id=row["owner_id"],
                    max_retries=max_retries,
                    retry_delay_seconds=retry_delay_seconds,
                )
                _record_outcome(summary, outcome)
        last = batch[-1]
        cursor = (last["created_at"], last["ref"])
        if len(batch) < batch_size:
            break


async def _run_reverse(
    sessions: async_sessionmaker[AsyncSession],
    provider: FileStorageProvider,
    *,
    dry_run: bool,
    batch_size: int,
    max_retries: int,
    retry_delay_seconds: float,
    summary: _Summary,
) -> None:
    cursor: tuple[datetime, UUID] | None = None
    while True:
        conditions = [
            attachment_blob.c.storage_adapter == provider.adapter_type,
            attachment_blob.c.storage_fingerprint == provider.fingerprint,
            attachment_blob.c.storage_key.is_not(None),
            attachment_blob.c.storage_state == "stored",
            attachment_blob.c.content_cipher.is_(None),
            *_cursor_condition(cursor),
        ]
        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(
                            attachment_blob.c.ref,
                            attachment_blob.c.storage_key,
                            attachment_blob.c.created_at,
                        )
                        .where(*conditions)
                        .order_by(attachment_blob.c.created_at, attachment_blob.c.ref)
                        .limit(batch_size)
                    )
                )
                .mappings()
                .all()
            )
        batch = [dict(row) for row in rows]
        if not batch:
            break
        summary.batches += 1
        summary.eligible += len(batch)
        if not dry_run:
            for row in batch:
                storage_key = row["storage_key"]
                if storage_key is None:
                    continue
                outcome = await restore_provider_blob_row(
                    sessions,
                    provider,
                    ref=row["ref"],
                    storage_key=storage_key,
                    max_retries=max_retries,
                    retry_delay_seconds=retry_delay_seconds,
                )
                _record_outcome(summary, outcome)
        last = batch[-1]
        cursor = (last["created_at"], last["ref"])
        if len(batch) < batch_size:
            break

    async with sessions() as session:
        remaining = await session.scalar(
            select(func.count())
            .select_from(attachment_blob)
            .where(attachment_blob.c.content_cipher.is_(None))
        )
    total_without_cipher = int(remaining or 0)
    if dry_run:
        # Eligible rows are restorable; anything else without a ciphertext is
        # blocked (pending, pending_delete or foreign storage identity).
        summary.blocking = max(0, total_without_cipher - summary.eligible)
    else:
        summary.blocking = total_without_cipher


async def _run(
    install: InstallConfig,
    args: argparse.Namespace,
    summary: _Summary,
) -> None:
    provider = build_file_storage_provider(install.file_storage)
    summary.adapter_type = provider.adapter_type
    engine: AsyncEngine | None = None
    try:
        engine = create_null_pool_engine(
            install.server.postgres_dsn,
            timeout=5.0,
            command_timeout=30.0,
        )
        sessions = create_sessionmaker(engine)
        common = {
            "dry_run": bool(args.dry_run),
            "batch_size": int(args.batch_size),
            "max_retries": int(args.max_retries),
            "retry_delay_seconds": float(args.retry_delay_seconds),
            "summary": summary,
        }
        if args.mode == "reverse":
            await _run_reverse(sessions, provider, **common)
        else:
            await _run_forward(sessions, provider, **common)
    finally:
        try:
            await provider.aclose()
        finally:
            if engine is not None:
                await engine.dispose()


def _finish(summary: _Summary) -> int:
    if summary.code == "storage_fingerprint_mismatch":
        _print_summary(summary)
        return 1
    if summary.failed == 0 and summary.blocking == 0:
        summary.code = "ok"
        _print_summary(summary)
        return 0
    summary.code = "attachment_migration_incomplete"
    _print_summary(summary)
    return 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    summary = _Summary(mode=str(args.mode), dry_run=bool(args.dry_run))
    try:
        resolved = resolve_config_path(args.config)
        install = load_install_config(resolved)
    except InstallConfigError as exc:
        logger.error("attachment_migration_config_error code=%s", exc.code)
        summary.code = exc.code
        _print_summary(summary)
        return 2
    try:
        asyncio.run(_run(install, args, summary))
    except KeyboardInterrupt:
        summary.code = "attachment_migration_interrupted"
        _print_summary(summary)
        return 130
    except Exception as exc:  # noqa: BLE001 - never echo configuration or secrets.
        logger.error(
            "attachment_migration_failed exception_class=%s",
            type(exc).__name__,
        )
        summary.code = "attachment_migration_failed"
        _print_summary(summary)
        return 1
    return _finish(summary)


if __name__ == "__main__":
    raise SystemExit(main())
