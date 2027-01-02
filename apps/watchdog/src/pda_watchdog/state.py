"""Persistent watchdog state and heartbeat replay/sequence tracking."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from pda_watchdog.alerts import AlertEvent
from pda_watchdog.protocol import Heartbeat, ensure_utc_datetime


class WatchdogStateError(RuntimeError):
    """Raised when persisted watchdog state cannot be read or validated."""


class HeartbeatRejected(Exception):
    """Raised when a heartbeat fails nonce or sequence validation."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class MonitorState(StrEnum):
    INITIALIZING = "initializing"
    HEALTHY = "healthy"
    ALERTING = "alerting"


class WatchdogState(BaseModel):
    """Serializable monitor state, last accepted heartbeat, and nonce cache."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    state: MonitorState = MonitorState.INITIALIZING
    started_at: datetime
    last_seen: datetime | None = None
    last_sequence: int = Field(default=0, ge=0)
    nonces: dict[str, datetime] = Field(default_factory=dict)
    pending_alerts: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("started_at")
    @classmethod
    def _normalize_started_at(cls, value: datetime) -> datetime:
        return ensure_utc_datetime(value)

    @field_validator("last_seen")
    @classmethod
    def _normalize_last_seen(cls, value: datetime | None) -> datetime | None:
        return None if value is None else ensure_utc_datetime(value)

    @field_validator("nonces")
    @classmethod
    def _normalize_nonces(cls, value: dict[str, datetime]) -> dict[str, datetime]:
        return {nonce: ensure_utc_datetime(expiry) for nonce, expiry in value.items()}

    @field_validator("pending_alerts")
    @classmethod
    def _normalize_pending_alerts(
        cls, value: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return [
            AlertEvent.model_validate(item).model_dump(mode="json") for item in value
        ]


def atomic_write_text(path: Path, payload: str) -> None:
    """Atomically replace ``path`` with UTF-8 text using a sibling temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            descriptor = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        _restrict_permissions(temporary)
        os.replace(temporary, path)
        _restrict_permissions(path)
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise


def _restrict_permissions(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class WatchdogStateStore:
    """Single-process atomic JSON state store shared by receiver and detector."""

    def __init__(
        self, path: Path, *, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._path = Path(path)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def now(self) -> datetime:
        return ensure_utc_datetime(self._clock())

    def load(self) -> WatchdogState:
        with self._lock:
            return self._load_locked()

    def accept_heartbeat(
        self,
        heartbeat: Heartbeat,
        *,
        nonce_ttl_seconds: float,
        now: datetime | None = None,
    ) -> WatchdogState:
        """Validate nonce then sequence, persist acceptance, or reject unchanged."""
        if nonce_ttl_seconds <= 0:
            raise ValueError("nonce_ttl_seconds must be positive")
        current = self.now() if now is None else ensure_utc_datetime(now)
        with self._lock:
            state = self._load_locked()
            active = _active_nonces(state.nonces, current)
            if heartbeat.nonce in active:
                raise HeartbeatRejected("replayed_nonce")
            if heartbeat.sequence <= state.last_sequence:
                raise HeartbeatRejected("stale_sequence")
            updated = state.model_copy(
                update={
                    "last_seen": current,
                    "last_sequence": heartbeat.sequence,
                    "nonces": {
                        **active,
                        heartbeat.nonce: current + timedelta(seconds=nonce_ttl_seconds),
                    },
                }
            )
            self._save_locked(updated)
            return updated

    def mark_alerting(
        self,
        *,
        now: datetime,
        threshold_seconds: float,
        pending_alert: Callable[[WatchdogState], dict[str, Any]] | None = None,
    ) -> WatchdogState | None:
        """Transition to alerting once the miss threshold is reached.

        ``pending_alert`` runs under the store lock and its payload is appended
        to ``pending_alerts`` in the same atomic state write.
        """
        current = ensure_utc_datetime(now)
        with self._lock:
            state = self._load_locked()
            if state.state is MonitorState.ALERTING:
                return None
            reference = (
                state.last_seen if state.last_seen is not None else state.started_at
            )
            if (current - reference).total_seconds() < threshold_seconds:
                return None
            updated = state.model_copy(update={"state": MonitorState.ALERTING})
            if pending_alert is not None:
                updated = updated.model_copy(
                    update={
                        "pending_alerts": [
                            *state.pending_alerts,
                            pending_alert(updated),
                        ]
                    }
                )
            self._save_locked(updated)
            return updated

    def promote_on_heartbeat(
        self,
        *,
        pending_alert: Callable[[WatchdogState], dict[str, Any]] | None = None,
    ) -> MonitorState | None:
        """Transition initializing/alerting to healthy; return the previous state.

        ``pending_alert`` is appended only when the previous state was
        ``alerting``, in the same atomic state write as the transition.
        """
        with self._lock:
            state = self._load_locked()
            if state.state is MonitorState.HEALTHY:
                return None
            previous = state.state
            updated = state.model_copy(update={"state": MonitorState.HEALTHY})
            if previous is MonitorState.ALERTING and pending_alert is not None:
                updated = updated.model_copy(
                    update={
                        "pending_alerts": [
                            *state.pending_alerts,
                            pending_alert(updated),
                        ]
                    }
                )
            self._save_locked(updated)
            return previous

    def peek_pending_alert(self) -> dict[str, Any] | None:
        """Return the head pending alert payload without removing it."""
        with self._lock:
            state = self._load_locked()
            if not state.pending_alerts:
                return None
            return dict(state.pending_alerts[0])

    def remove_pending_alert(self, event_id: str) -> WatchdogState:
        """Remove the head pending alert when it matches ``event_id`` and persist."""
        with self._lock:
            state = self._load_locked()
            if not state.pending_alerts:
                return state
            if state.pending_alerts[0].get("event_id") != event_id:
                return state
            updated = state.model_copy(
                update={"pending_alerts": state.pending_alerts[1:]}
            )
            self._save_locked(updated)
            return updated

    def _load_locked(self) -> WatchdogState:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            state = WatchdogState(started_at=self.now())
            self._save_locked(state)
            return state
        except OSError:
            raise WatchdogStateError("watchdog state file could not be read") from None
        try:
            state = WatchdogState.model_validate(json.loads(raw))
        except json.JSONDecodeError, ValidationError:
            raise WatchdogStateError("watchdog state file is invalid") from None
        return state

    def _save_locked(self, state: WatchdogState) -> None:
        payload = (
            json.dumps(
                state.model_dump(mode="json"),
                separators=(",", ":"),
                sort_keys=True,
                ensure_ascii=False,
            )
            + "\n"
        )
        atomic_write_text(self._path, payload)


def _active_nonces(nonces: dict[str, datetime], now: datetime) -> dict[str, datetime]:
    return {nonce: expiry for nonce, expiry in nonces.items() if expiry > now}


__all__ = [
    "HeartbeatRejected",
    "MonitorState",
    "WatchdogState",
    "WatchdogStateError",
    "WatchdogStateStore",
    "atomic_write_text",
]
