"""Signed heartbeat emitter with an atomically persisted monotonic sequence."""

from __future__ import annotations

import json
import logging
import secrets
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx2
from pydantic import BaseModel, ConfigDict, Field

from pda_watchdog.protocol import (
    HEARTBEAT_SIGNATURE_HEADER,
    MIN_SECRET_BYTES,
    Heartbeat,
    encode_heartbeat,
    ensure_utc_datetime,
    require_https_url,
    sign_body,
    validate_instance_id,
)
from pda_watchdog.state import atomic_write_text

logger = logging.getLogger(__name__)

_MAX_RESPONSE_BYTES = 4096


class SequenceFileError(RuntimeError):
    """Raised when the emitter sequence file cannot be read or validated."""


class HeartbeatEmitResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    delivered: bool
    sequence: int = Field(ge=1)
    status_code: int | None = None
    error: str | None = None


async def _drain_bounded(
    response: httpx2.Response, limit: int = _MAX_RESPONSE_BYTES
) -> None:
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total >= limit:
                break
    except httpx2.HTTPError:
        return


class _SequenceStore:
    """Persists the last emitted sequence atomically before each send."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def next_sequence(self) -> int:
        with self._lock:
            next_value = self._read_last_sequence() + 1
            payload = (
                json.dumps(
                    {"schema_version": 1, "last_sequence": next_value},
                    separators=(",", ":"),
                    sort_keys=True,
                )
                + "\n"
            )
            atomic_write_text(self._path, payload)
            return next_value

    def _read_last_sequence(self) -> int:
        if not self._path.exists():
            return 0
        try:
            raw = self._path.read_text(encoding="utf-8")
        except OSError:
            raise SequenceFileError(
                "heartbeat sequence file could not be read"
            ) from None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise SequenceFileError("heartbeat sequence file is invalid") from None
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise SequenceFileError("heartbeat sequence file is invalid")
        value = data.get("last_sequence")
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise SequenceFileError("heartbeat sequence file is invalid")
        return value


class HeartbeatEmitter:
    """Builds, signs, and POSTs five-field heartbeats over HTTPS only."""

    def __init__(
        self,
        endpoint: str,
        instance_id: str,
        secret: bytes,
        sequence_file: Path,
        *,
        clock: Callable[[], datetime] | None = None,
        timeout_seconds: float = 10.0,
        transport: httpx2.AsyncBaseTransport | None = None,
        nonce_factory: Callable[[], str] | None = None,
    ) -> None:
        self._endpoint = require_https_url(endpoint)
        self._instance_id = validate_instance_id(instance_id)
        if len(secret) < MIN_SECRET_BYTES:
            raise ValueError("heartbeat secret must be at least 32 bytes")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._secret = secret
        self._sequence_store = _SequenceStore(Path(sequence_file))
        self._now = clock or (lambda: datetime.now(UTC))
        self._timeout_seconds = float(timeout_seconds)
        self._transport = transport
        self._nonce_factory = nonce_factory or (lambda: secrets.token_hex(16))

    async def emit(self) -> HeartbeatEmitResult:
        sequence = self._sequence_store.next_sequence()
        heartbeat = Heartbeat(
            instance_id=self._instance_id,
            schema_version=1,
            sequence=sequence,
            timestamp=ensure_utc_datetime(self._now()),
            nonce=self._nonce_factory(),
        )
        body = encode_heartbeat(heartbeat)
        headers = {
            "Content-Type": "application/json",
            HEARTBEAT_SIGNATURE_HEADER: sign_body(self._secret, body),
            "User-Agent": "pda-watchdog/1",
        }
        status: int | None = None
        try:
            async with (
                httpx2.AsyncClient(
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=self._timeout_seconds,
                ) as client,
                client.stream(
                    "POST", self._endpoint, headers=headers, content=body
                ) as response,
            ):
                status = response.status_code
                await _drain_bounded(response)
        except httpx2.HTTPError, OSError:
            logger.warning(
                "watchdog_heartbeat_emit_failed sequence=%s error=network", sequence
            )
            return HeartbeatEmitResult(
                delivered=False, sequence=sequence, error="network_error"
            )
        if status is not None and 200 <= status < 300:
            return HeartbeatEmitResult(
                delivered=True, sequence=sequence, status_code=status
            )
        logger.warning(
            "watchdog_heartbeat_emit_failed sequence=%s status=%s", sequence, status
        )
        return HeartbeatEmitResult(
            delivered=False,
            sequence=sequence,
            status_code=status,
            error=f"http_{status}" if status is not None else "network_error",
        )


__all__ = [
    "HeartbeatEmitResult",
    "HeartbeatEmitter",
    "SequenceFileError",
]
