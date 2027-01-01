"""Wire the external watchdog heartbeat emitter into the API server (Issue #39)."""

from __future__ import annotations

import asyncio
import logging

import httpx2

from pda_logging.redaction import classify_exception
from pda_persistence.env_config import ServerEnvConfig
from pda_watchdog.config import EmitterConfig
from pda_watchdog.emitter import HeartbeatEmitter
from pda_watchdog.protocol import load_secret

logger = logging.getLogger(__name__)


def build_watchdog_emitter(
    config: ServerEnvConfig,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> HeartbeatEmitter | None:
    """Build the signed heartbeat emitter when ``server.watchdog`` is enabled.

    Returns ``None`` when the section is absent or disabled. No database or
    Redis access is required; the only external input is the secret file.
    """
    watchdog = config.watchdog
    if watchdog is None or not watchdog.enabled:
        return None
    if watchdog.heartbeat_url is None or watchdog.heartbeat_secret_ref is None:
        raise ValueError("watchdog emitter requires heartbeat_url and secret ref")
    emitter_config = EmitterConfig(
        heartbeat_url=watchdog.heartbeat_url,
        instance_id=watchdog.instance_id,
        heartbeat_secret_ref=watchdog.heartbeat_secret_ref,
        sequence_file=watchdog.sequence_file,
        interval_seconds=float(watchdog.heartbeat_interval_seconds),
    )
    secret = load_secret(emitter_config.heartbeat_secret_ref)
    return HeartbeatEmitter(
        emitter_config.heartbeat_url,
        emitter_config.instance_id,
        secret,
        emitter_config.sequence_file,
        timeout_seconds=emitter_config.timeout_seconds,
        transport=transport,
    )


async def run_heartbeat_loop(
    emitter: HeartbeatEmitter, *, interval_seconds: float
) -> None:
    """Emit one heartbeat per interval until cancelled.

    Transport failures are already converted to failed results by the emitter;
    any other unexpected error is logged without secret material so the loop
    keeps running for the next tick.
    """
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    while True:
        try:
            await emitter.emit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - loop stays alive.
            exception_class, reason = classify_exception(exc)
            logger.warning(
                "watchdog_heartbeat_emit_error exception_class=%s reason=%s",
                exception_class,
                reason,
            )
        await asyncio.sleep(interval_seconds)


__all__ = ["build_watchdog_emitter", "run_heartbeat_loop"]
