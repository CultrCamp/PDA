"""Independent notification delivery worker CLI (``python -m pda_worker.notify``).

This entrypoint only wires notification channel and Web Push delivery. Its
module import stays lightweight and must never load the LLM gateway, agent
runtime, tool service, or MCP modules.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import signal
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pda_logging import LoggingRuntimeConfig, configure_logging

if TYPE_CHECKING:
    from pda_notifications.channels.store import NotificationDeliveryStore
    from pda_notifications.worker import NotifyWorker
    from pda_persistence.env_config import ServerEnvConfig
    from pda_persistence.install_config import InstallConfig

logger = logging.getLogger(__name__)

DEFAULT_POLL_INTERVAL = 1.0


@dataclass(slots=True)
class NotifyRuntime:
    """Running notification worker plus its persistence/cleanup hooks."""

    worker: NotifyWorker
    store: NotificationDeliveryStore
    close: Callable[[], Awaitable[None]]
    reload_policy: Callable[[], Awaitable[None]] | None = None

    async def aclose(self) -> None:
        await self.close()


def _positive_interval(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise argparse.ArgumentTypeError("poll interval must be a number") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("poll interval must be positive")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pda_worker.notify")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument(
        "--poll-interval",
        type=_positive_interval,
        default=DEFAULT_POLL_INTERVAL,
    )
    parser.add_argument("--once", action="store_true")
    return parser


def _logging_runtime_config(server: ServerEnvConfig) -> LoggingRuntimeConfig:
    logging_config = server.resolved_logging
    level = logging_config.level
    if server.logging is None and server.debug:
        level = "debug"
    return LoggingRuntimeConfig(
        level=level,
        debug=server.debug,
        component_levels=logging_config.component_levels,
        third_party_levels=logging_config.third_party_levels,
        format=logging_config.format,
        timezone=logging_config.timezone or server.timezone,
        file=logging_config.file,
        max_bytes=logging_config.max_bytes,
        backup_count=logging_config.backup_count,
        max_field_length=logging_config.max_field_length,
        max_line_bytes=logging_config.max_line_bytes,
        sampling=logging_config.sampling,
    )


def _configure_worker_logging(server: ServerEnvConfig) -> None:
    configure_logging(_logging_runtime_config(server))


def _safe_error_code(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    return type(exc).__name__


async def build_runtime(
    install: InstallConfig, *, config_path: Path | None = None
) -> NotifyRuntime:
    """Create notification-only dependencies and a DB engine for one worker."""
    from pda_persistence.db import create_engine

    config = install.server
    engine = create_engine(
        config.postgres_dsn,
        pool_size=2,
        pool_timeout=5.0,
        command_timeout=5.0,
    )
    try:
        return await _build_runtime_on_engine(install, engine, config_path=config_path)
    except BaseException:
        await engine.dispose()
        raise


async def _build_runtime_on_engine(
    install: InstallConfig, engine, *, config_path: Path | None = None
) -> NotifyRuntime:
    from sqlalchemy import select

    from pda_notifications.channels.safe_destination import SafeDestinationValidator
    from pda_notifications.delivery import NotificationDeliveryOrchestrator
    from pda_notifications.policy import NotificationPolicy
    from pda_notifications.push import PushDispatcher
    from pda_notifications.service import NotificationService
    from pda_notifications.worker import NotifyWorker
    from pda_persistence.db import create_sessionmaker
    from pda_persistence.env_config import ensure_key_ring, ensure_vapid_keys
    from pda_persistence.install_config import resolve_config_path
    from pda_persistence.notifications import (
        PostgresNotificationPolicyStore,
        PostgresNotificationStore,
    )
    from pda_persistence.schema import owner
    from pda_persistence.server_timezone import (
        PostgresServerTimezoneStore,
        ServerTimezoneResolver,
    )

    config = install.server
    sessions = create_sessionmaker(engine)
    async with sessions() as session:
        owner_id = (
            await session.execute(select(owner.c.id).limit(1))
        ).scalar_one_or_none()

    resolved_config_path = config_path or resolve_config_path()
    timezone_resolver = ServerTimezoneResolver(
        PostgresServerTimezoneStore(sessions),
        resolved_config_path,
        fallback_timezone=config.timezone,
    )
    await timezone_resolver.initialize()

    def current_timezone() -> ZoneInfo:
        return timezone_resolver.zoneinfo

    cipher = ensure_key_ring(config.chat_keys_ref, config.active_key_version)
    store = PostgresNotificationStore(sessions, cipher)
    now = datetime.now(UTC)
    if owner_id is not None and config.notifications is not None:
        await store.seed_from_config(owner_id, config.notifications, now)

    policy_store = PostgresNotificationPolicyStore(sessions)
    if owner_id is not None:
        policy, _version = await policy_store.get(owner_id)
    else:
        policy = NotificationPolicy()

    service = NotificationService(store, policy=policy, timezone=current_timezone)
    vapid_keys = ensure_vapid_keys(config.vapid_keys_ref)
    push_dispatcher = PushDispatcher(
        service,
        vapid=vapid_keys,
        subject=config.vapid_subject,
    )
    extra_allowed_ports = (
        config.notifications.network.extra_allowed_ports
        if config.notifications is not None
        else ()
    )
    validator = SafeDestinationValidator(extra_allowed_ports=extra_allowed_ports)
    orchestrator = NotificationDeliveryOrchestrator(
        store,
        service=service,
        validator=validator,
        timezone=current_timezone,
    )
    worker = NotifyWorker(
        store,
        orchestrator=orchestrator,
        service=service,
        push_dispatcher=push_dispatcher,
    )

    async def reload_policy() -> None:
        await timezone_resolver.resolve()
        if owner_id is None:
            return
        current, _version = await policy_store.get(owner_id)
        service.set_policy(current)

    async def close() -> None:
        await engine.dispose()

    return NotifyRuntime(
        worker=worker,
        store=store,
        close=close,
        reload_policy=reload_policy,
    )


async def _heartbeat(runtime: NotifyRuntime) -> None:
    await runtime.store.record_heartbeat(
        runtime.worker.worker_id,
        datetime.now(UTC),
        status="ready",
    )


def _install_stop_handlers(
    loop: asyncio.AbstractEventLoop, stop: asyncio.Event
) -> list[tuple[signal.Signals, Any]]:
    installed: list[tuple[signal.Signals, Any]] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError, RuntimeError:
            previous = signal.getsignal(sig)

            def _handler(
                _signum: int,
                _frame: object,
                *,
                _loop: asyncio.AbstractEventLoop = loop,
                _stop: asyncio.Event = stop,
            ) -> None:
                _loop.call_soon_threadsafe(_stop.set)

            try:
                signal.signal(sig, _handler)
            except ValueError:
                continue
            installed.append((sig, previous))
        else:
            installed.append((sig, None))
    return installed


def _restore_stop_handlers(
    loop: asyncio.AbstractEventLoop,
    installed: list[tuple[signal.Signals, Any]],
) -> None:
    for sig, previous in installed:
        if previous is None:
            with suppress(NotImplementedError, RuntimeError, ValueError):
                loop.remove_signal_handler(sig)
        else:
            with suppress(OSError, ValueError):
                signal.signal(sig, previous)


async def _serve(runtime: NotifyRuntime, poll_interval: float) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed = _install_stop_handlers(loop, stop)
    try:
        while not stop.is_set():
            try:
                if runtime.reload_policy is not None:
                    await runtime.reload_policy()
                await runtime.worker.tick()
                await _heartbeat(runtime)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - log safe code only
                logger.error(
                    "notify_worker_iteration_failed code=%s",
                    _safe_error_code(exc),
                )
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_interval)
            except TimeoutError:
                continue
    finally:
        _restore_stop_handlers(loop, installed)


async def _run(
    install: InstallConfig,
    *,
    poll_interval: float,
    once: bool,
    config_path: Path | None = None,
) -> int:
    runtime = await build_runtime(install, config_path=config_path)
    try:
        if once:
            if runtime.reload_policy is not None:
                await runtime.reload_policy()
            await runtime.worker.tick()
            await _heartbeat(runtime)
            return 0
        await _serve(runtime, poll_interval)
        return 0
    finally:
        await runtime.aclose()


def main(argv: list[str] | None = None) -> int:
    from pda_persistence.install_config import (
        InstallConfigError,
        load_install_config_for_boot,
        resolve_config_path,
    )

    configure_logging(LoggingRuntimeConfig(level="info"))
    args = _parser().parse_args(argv)
    resolved = resolve_config_path(args.config)
    try:
        install = load_install_config_for_boot(resolved)
    except InstallConfigError as exc:
        logger.error("notify_worker_config_error code=%s", exc.code)
        return 2
    _configure_worker_logging(install.server)
    try:
        return asyncio.run(
            _run(
                install,
                poll_interval=args.poll_interval,
                once=args.once,
                config_path=resolved,
            )
        )
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001 - never expose configuration or secrets
        logger.error("notify_worker_failed code=%s", _safe_error_code(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
