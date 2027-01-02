"""HTTPS heartbeat receiver for the standalone external watchdog."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from pda_watchdog.config import WatchdogConfig
from pda_watchdog.detector import HeartbeatMonitor
from pda_watchdog.protocol import (
    HEARTBEAT_SIGNATURE_HEADER,
    MAX_HEARTBEAT_BODY_BYTES,
    MIN_SECRET_BYTES,
    Heartbeat,
    verify_signature,
)
from pda_watchdog.state import HeartbeatRejected, WatchdogStateStore

logger = logging.getLogger(__name__)

_NO_STORE = {"Cache-Control": "no-store"}


def _error(status_code: int, code: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content={"error": code}, headers=_NO_STORE
    )


def _tls_ok(request: Request, config: WatchdogConfig) -> bool:
    if request.url.scheme == "https":
        return True
    if not config.trust_proxy_tls_header:
        return False
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",", 1)[0].strip().lower() == "https"


async def _read_body(request: Request) -> bytes | None:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_HEARTBEAT_BODY_BYTES:
            return None
    return bytes(body)


def _parse_heartbeat(body: bytes) -> Heartbeat | None:
    try:
        payload = json.loads(body)
    except json.JSONDecodeError, UnicodeDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    try:
        return Heartbeat.model_validate(payload)
    except ValidationError:
        return None


async def _detector_loop(monitor: HeartbeatMonitor, interval_seconds: float) -> None:
    while True:
        try:
            await monitor.tick()
        except Exception:
            logger.exception("watchdog_detector_tick_failed")
        await asyncio.sleep(interval_seconds)


def create_app(
    config: WatchdogConfig,
    *,
    store: WatchdogStateStore,
    monitor: HeartbeatMonitor,
    heartbeat_secret: bytes,
    alert_secret: bytes | None = None,
    detector_interval_seconds: float | None = None,
) -> FastAPI:
    """Build the receiver app with the specified validation order."""
    if len(heartbeat_secret) < MIN_SECRET_BYTES:
        raise ValueError("heartbeat secret must be at least 32 bytes")
    if alert_secret is not None:
        if len(alert_secret) < MIN_SECRET_BYTES:
            raise ValueError("alert secret must be at least 32 bytes")
        if hmac.compare_digest(heartbeat_secret, alert_secret):
            raise ValueError("heartbeat and alert secrets must be distinct")
    if detector_interval_seconds is not None and detector_interval_seconds <= 0:
        raise ValueError("detector_interval_seconds must be positive")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        task: asyncio.Task[None] | None = None
        if detector_interval_seconds is not None:
            task = asyncio.create_task(
                _detector_loop(monitor, float(detector_interval_seconds))
            )
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(
        title="PDA Watchdog",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.watchdog_config = config
    app.state.watchdog_store = store
    app.state.watchdog_monitor = monitor

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse(
            status_code=200, content={"status": "ok"}, headers=_NO_STORE
        )

    @app.post("/heartbeat")
    async def receive_heartbeat(request: Request) -> JSONResponse:
        if not _tls_ok(request, config):
            return _error(400, "tls_required")
        body = await _read_body(request)
        if body is None:
            return _error(413, "payload_too_large")
        signature = request.headers.get(HEARTBEAT_SIGNATURE_HEADER)
        if not verify_signature(heartbeat_secret, body, signature):
            return _error(401, "invalid_signature")
        heartbeat = _parse_heartbeat(body)
        if heartbeat is None:
            return _error(422, "invalid_heartbeat")
        if heartbeat.instance_id != config.instance_id:
            return _error(403, "instance_mismatch")
        now = store.now()
        if (
            abs((heartbeat.timestamp - now).total_seconds())
            > config.timestamp_window_seconds
        ):
            return _error(400, "stale_timestamp")
        try:
            store.accept_heartbeat(
                heartbeat,
                now=now,
                nonce_ttl_seconds=config.nonce_ttl_seconds,
            )
        except HeartbeatRejected as exc:
            return _error(409, exc.code)
        try:
            await monitor.on_heartbeat_accepted()
        except Exception:
            logger.exception("watchdog_heartbeat_post_accept_failed")
        return JSONResponse(
            status_code=200, content={"status": "accepted"}, headers=_NO_STORE
        )

    return app


__all__ = ["create_app"]
