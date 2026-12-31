"""Test doubles for notification channel providers."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable

from pda_notifications.channels.base import (
    DeliveryResult,
    NotificationEnvelope,
)
from pda_notifications.channels.config import ChannelKind


class MockNotificationProvider:
    """Scripted provider used by unit tests; records every envelope."""

    def __init__(
        self,
        kind: ChannelKind = "webhook",
        *,
        results: Iterable[DeliveryResult] | None = None,
        default: DeliveryResult | None = None,
    ) -> None:
        self.kind = kind
        self._results: deque[DeliveryResult] = deque(results or ())
        self._default = default or DeliveryResult(
            outcome="sent", provider_id="mock", recipient_count=1
        )
        self.events: list[NotificationEnvelope] = []

    def queue(self, result: DeliveryResult) -> None:
        self._results.append(result)

    async def send(self, event: NotificationEnvelope) -> DeliveryResult:
        self.events.append(event)
        if self._results:
            return self._results.popleft()
        return self._default


__all__ = ["MockNotificationProvider"]
