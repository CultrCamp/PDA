"""Entrypoint for the standalone external watchdog service."""

from __future__ import annotations

import argparse
import hmac
import logging
import os
from pathlib import Path

import uvicorn

from pda_watchdog.alerts import WebhookAlertChannel
from pda_watchdog.config import (
    WatchdogConfigError,
    load_config,
    validate_serving_tls,
)
from pda_watchdog.detector import HeartbeatMonitor
from pda_watchdog.protocol import WatchdogSecretError, load_secret
from pda_watchdog.server import create_app
from pda_watchdog.state import WatchdogStateError, WatchdogStateStore

logger = logging.getLogger(__name__)


def _parse_config_path(argv: list[str] | None) -> Path:
    parser = argparse.ArgumentParser(prog="pda-watchdog")
    parser.add_argument(
        "--config",
        type=Path,
        default=os.environ.get("PDA_WATCHDOG_CONFIG") or None,
    )
    args = parser.parse_args(argv)
    if args.config is None:
        parser.error("--config or PDA_WATCHDOG_CONFIG is required")
    return Path(args.config)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        config = load_config(_parse_config_path(argv))
        validate_serving_tls(config)
        heartbeat_secret = load_secret(config.heartbeat_secret_ref)
        alert_secret = load_secret(config.alert_secret_ref)
        if hmac.compare_digest(heartbeat_secret, alert_secret):
            raise WatchdogConfigError("heartbeat and alert secrets must be distinct")
        store = WatchdogStateStore(config.state_file)
        channel = WebhookAlertChannel(
            config.alert_webhook_url,
            alert_secret,
            timeout_seconds=config.alert_timeout_seconds,
            max_retries=config.alert_max_retries,
            retry_backoff_seconds=config.alert_retry_backoff_seconds,
        )
        monitor = HeartbeatMonitor(
            store,
            channel,
            instance_id=config.instance_id,
            expected_interval_seconds=config.expected_interval_seconds,
            miss_threshold=config.miss_threshold,
        )
    except (
        WatchdogConfigError,
        WatchdogSecretError,
        WatchdogStateError,
        ValueError,
        OSError,
    ) as exc:
        logger.error("watchdog_startup_failed error=%s", exc)
        return 2
    detector_interval = max(0.1, min(config.expected_interval_seconds / 2.0, 5.0))
    app = create_app(
        config,
        store=store,
        monitor=monitor,
        heartbeat_secret=heartbeat_secret,
        alert_secret=alert_secret,
        detector_interval_seconds=detector_interval,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=config.listen_host,
            port=config.listen_port,
            proxy_headers=False,
            log_level="info",
            ssl_certfile=(
                None if config.tls_certfile is None else str(config.tls_certfile)
            ),
            ssl_keyfile=(
                None if config.tls_keyfile is None else str(config.tls_keyfile)
            ),
        )
    )
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
