"""Heartbeat miss detector and alert state machine."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pda_watchdog.alerts import (
    AlertChannel,
    AlertEvent,
    AlertKind,
    build_alert_event,
)
from pda_watchdog.protocol import validate_instance_id
from pda_watchdog.state import (
    MonitorState,
    WatchdogState,
    WatchdogStateStore,
)

logger = logging.getLogger(__name__)


class HeartbeatMonitor:
    """Tracks heartbeat freshness and emits one alert per state transition."""

    def __init__(
        self,
        store: WatchdogStateStore,
        alert_channel: AlertChannel,
        *,
        instance_id: str,
        expected_interval_seconds: float,
        miss_threshold: int,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if expected_interval_seconds <= 0:
            raise ValueError("expected_interval_seconds must be positive")
        if miss_threshold < 1:
            raise ValueError("miss_threshold must be at least 1")
        self._store = store
        self._channel = alert_channel
        self._instance_id = validate_instance_id(instance_id)
        self._expected_interval_seconds = float(expected_interval_seconds)
        self._miss_threshold = int(miss_threshold)
        self._now = clock or store.now
        self._send_lock = asyncio.Lock()
        # Capture started_at at monitor startup rather than on the first tick.
        self._store.load()

    @property
    def threshold_seconds(self) -> float:
        return self._expected_interval_seconds * self._miss_threshold

    async def tick(self) -> AlertEvent | None:
        """Enter alerting and emit one CRITICAL alert once the threshold passes."""
        now = self._now()
        created: list[AlertEvent] = []

        def build_failure(state: WatchdogState) -> dict[str, Any]:
            event = build_alert_event(
                AlertKind.FAILURE,
                instance_id=self._instance_id,
                occurred_at=now,
                threshold_seconds=self.threshold_seconds,
                last_seen=state.last_seen,
            )
            created.append(event)
            return event.model_dump(mode="json")

        updated = self._store.mark_alerting(
            now=now,
            threshold_seconds=self.threshold_seconds,
            pending_alert=build_failure,
        )
        event = created[0] if updated is not None and created else None
        await self.flush_pending()
        return event

    async def on_heartbeat_accepted(self) -> AlertEvent | None:
        """Transition to healthy and emit one INFO recovery alert after alerting."""
        created: list[AlertEvent] = []

        def build_recovery(state: WatchdogState) -> dict[str, Any]:
            event = build_alert_event(
                AlertKind.RECOVERY,
                instance_id=self._instance_id,
                occurred_at=self._now(),
                last_seen=state.last_seen,
            )
            created.append(event)
            return event.model_dump(mode="json")

        previous = self._store.promote_on_heartbeat(pending_alert=build_recovery)
        event = created[0] if previous is MonitorState.ALERTING and created else None
        await self.flush_pending()
        return event

    async def flush_pending(self) -> list[AlertEvent]:
        """Deliver queued alerts in FIFO order, stopping at the first failure."""
        delivered: list[AlertEvent] = []
        async with self._send_lock:
            while True:
                payload = self._store.peek_pending_alert()
                if payload is None:
                    break
                event = AlertEvent.model_validate(payload)
                if not await self._send(event):
                    break
                self._store.remove_pending_alert(event.event_id)
                delivered.append(event)
        return delivered

    async def _send(self, event: AlertEvent) -> bool:
        try:
            result = await self._channel.send(event)
        except Exception:
            logger.exception(
                "watchdog_alert_send_failed event_id=%s kind=%s",
                event.event_id,
                event.kind,
            )
            return False
        if not result.delivered:
            logger.warning(
                "watchdog_alert_not_delivered event_id=%s kind=%s attempts=%s error=%s",
                event.event_id,
                event.kind,
                result.attempts,
                result.error,
            )
            return False
        return True


__all__ = ["HeartbeatMonitor"]
