import asyncio
import base64
import json
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from pydantic import ValidationError

from pda_api.watchdog_heartbeat import build_watchdog_emitter, run_heartbeat_loop
from pda_persistence.env_config import ServerEnvConfig, WatchdogConfig
from pda_persistence.install_config import (
    InstallConfig,
    load_install_config,
    render_install_yaml,
    render_normalized_install_yaml,
    write_install_config,
)
from pda_watchdog.alerts import AlertDeliveryResult
from pda_watchdog.config import WatchdogConfig as WatchdogServiceConfig
from pda_watchdog.detector import HeartbeatMonitor
from pda_watchdog.emitter import HeartbeatEmitter
from pda_watchdog.protocol import HEARTBEAT_SIGNATURE_HEADER, verify_signature
from pda_watchdog.server import create_app as create_watchdog_app
from pda_watchdog.state import MonitorState, WatchdogStateStore

INSTANCE_ID = "assistant-01"
SECRET_BYTES = bytes(range(32))
ALERT_SECRET_BYTES = bytes(range(32, 64))
ORIGIN = "https://watchdog.invalid"
SERVER_BASE: dict[str, Any] = {
    "postgres_host": "db.example.test",
    "postgres_port": 5432,
    "postgres_database": "pda",
    "postgres_username": "owner",
    "postgres_password": "db-secret",
    "origin": "https://companion.example.test",
    "timezone": "Asia/Seoul",
}


def _server(**overrides: object) -> ServerEnvConfig:
    return ServerEnvConfig.model_validate({**SERVER_BASE, **overrides})


def _write_secret(path: Path, value: bytes = SECRET_BYTES) -> Path:
    path.write_text(base64.b64encode(value).decode("ascii") + "\n", encoding="utf-8")
    return path


def _enabled_watchdog(secret_path: Path, sequence_file: Path) -> dict[str, object]:
    return {
        "enabled": True,
        "heartbeat_url": ORIGIN + "/heartbeat",
        "instance_id": INSTANCE_ID,
        "heartbeat_interval_seconds": 30,
        "heartbeat_secret_ref": str(secret_path),
        "sequence_file": str(sequence_file),
    }


class RecordingChannel:
    def __init__(self) -> None:
        self.events: list[object] = []

    async def send(self, event: object) -> AlertDeliveryResult:
        self.events.append(event)
        return AlertDeliveryResult(delivered=True, attempts=1, status_code=200)


def _watchdog_service(
    tmp_path: Path, secret_path: Path
) -> tuple[
    WatchdogServiceConfig,
    WatchdogStateStore,
    RecordingChannel,
    HeartbeatMonitor,
]:
    alert_secret_path = _write_secret(tmp_path / "alert.secret", ALERT_SECRET_BYTES)
    config = WatchdogServiceConfig(
        instance_id=INSTANCE_ID,
        expected_interval_seconds=60,
        miss_threshold=3,
        heartbeat_secret_ref=secret_path,
        alert_secret_ref=alert_secret_path,
        alert_webhook_url="https://alerts.invalid/pda/watchdog",
        state_file=tmp_path / "watchdog-state.json",
    )
    store = WatchdogStateStore(config.state_file)
    channel = RecordingChannel()
    monitor = HeartbeatMonitor(
        store,
        channel,
        instance_id=config.instance_id,
        expected_interval_seconds=config.expected_interval_seconds,
        miss_threshold=config.miss_threshold,
    )
    return config, store, channel, monitor


async def _wait_for(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.01)


def test_emitter_delivers_signed_heartbeats_to_watchdog_app(tmp_path: Path) -> None:
    secret_path = _write_secret(tmp_path / "heartbeat.secret")
    sequence_file = tmp_path / "sequence.json"
    config, store, channel, monitor = _watchdog_service(tmp_path, secret_path)
    app = create_watchdog_app(
        config,
        store=store,
        monitor=monitor,
        heartbeat_secret=SECRET_BYTES,
    )
    server_config = _server(
        watchdog=_enabled_watchdog(secret_path, sequence_file),
    )
    emitter = build_watchdog_emitter(
        server_config, transport=httpx2.ASGITransport(app=app)
    )
    assert isinstance(emitter, HeartbeatEmitter)

    async def scenario() -> None:
        first = await emitter.emit()
        second = await emitter.emit()
        assert first.delivered is True
        assert first.status_code == 200
        assert first.sequence == 1
        assert second.delivered is True
        assert second.status_code == 200
        assert second.sequence == 2

    asyncio.run(scenario())
    state = store.load()
    assert state.state is MonitorState.HEALTHY
    assert state.last_seen is not None
    assert state.last_sequence == 2
    assert len(state.nonces) == 2
    assert channel.events == []

    restarted = build_watchdog_emitter(
        server_config, transport=httpx2.ASGITransport(app=app)
    )
    assert isinstance(restarted, HeartbeatEmitter)
    third = asyncio.run(restarted.emit())
    assert third.delivered is True
    assert third.status_code == 200
    assert third.sequence == 3
    state = store.load()
    assert state.last_sequence == 3
    assert len(state.nonces) == 3
    assert json.loads(sequence_file.read_text(encoding="utf-8")) == {
        "schema_version": 1,
        "last_sequence": 3,
    }


def test_heartbeat_loop_survives_transient_transport_failure(
    tmp_path: Path,
) -> None:
    sequence_file = tmp_path / "sequence.json"
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx2.ConnectError("synthetic failure")
        return httpx2.Response(200, json={"status": "accepted"})

    emitter = HeartbeatEmitter(
        ORIGIN + "/heartbeat",
        INSTANCE_ID,
        SECRET_BYTES,
        sequence_file,
        transport=httpx2.MockTransport(handler),
    )

    async def scenario() -> None:
        task = asyncio.create_task(run_heartbeat_loop(emitter, interval_seconds=0.01))
        try:
            await _wait_for(lambda: len(calls) >= 2)
            assert task.done() is False
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(scenario())
    assert len(calls) >= 2
    stored = json.loads(sequence_file.read_text(encoding="utf-8"))
    assert stored["last_sequence"] >= 2


def test_heartbeat_loop_rejects_non_positive_interval(tmp_path: Path) -> None:
    emitter = HeartbeatEmitter(
        ORIGIN + "/heartbeat",
        INSTANCE_ID,
        SECRET_BYTES,
        tmp_path / "sequence.json",
        transport=httpx2.MockTransport(
            lambda _: httpx2.Response(200, json={"status": "accepted"})
        ),
    )
    with pytest.raises(ValueError):
        asyncio.run(run_heartbeat_loop(emitter, interval_seconds=0))


def test_watchdog_config_defaults_and_rejects_unknown_keys() -> None:
    config = WatchdogConfig()
    assert config.enabled is False
    assert config.heartbeat_url is None
    assert config.instance_id == "pda-assistant"
    assert config.heartbeat_interval_seconds == 60
    assert config.heartbeat_secret_ref is None
    assert config.sequence_file == Path(
        "./deploy/.smoke-secrets/watchdog-sequence.json"
    )

    with pytest.raises(ValidationError):
        WatchdogConfig(unknown_key=True)
    with pytest.raises(ValidationError):
        _server(watchdog={"unknown_key": True})
    with pytest.raises(ValidationError):
        WatchdogConfig(heartbeat_interval_seconds=0)
    with pytest.raises(ValidationError):
        WatchdogConfig(instance_id="bad id")


@pytest.mark.parametrize(
    "url",
    [
        "http://watchdog.invalid/heartbeat",
        "https://user:pass@watchdog.invalid/heartbeat",
        "https://user@watchdog.invalid/heartbeat",
        "watchdog.invalid/heartbeat",
        "https://watchdog.invalid:not-a-port/heartbeat",
        "https://watchdog.invalid/heart beat",
    ],
)
def test_watchdog_config_rejects_insecure_heartbeat_urls(url: str) -> None:
    with pytest.raises(ValidationError):
        WatchdogConfig(
            enabled=True,
            heartbeat_url=url,
            heartbeat_secret_ref=Path("heartbeat.secret"),
        )
    with pytest.raises(ValidationError):
        _server(
            watchdog={
                "enabled": True,
                "heartbeat_url": url,
                "heartbeat_secret_ref": "heartbeat.secret",
            }
        )


def test_enabled_watchdog_requires_url_and_secret_ref() -> None:
    with pytest.raises(ValidationError):
        WatchdogConfig(enabled=True, heartbeat_secret_ref=Path("heartbeat.secret"))
    with pytest.raises(ValidationError):
        WatchdogConfig(enabled=True, heartbeat_url=ORIGIN + "/heartbeat")

    config = WatchdogConfig(
        enabled=True,
        heartbeat_url=ORIGIN + "/heartbeat",
        heartbeat_secret_ref=Path("heartbeat.secret"),
    )
    assert config.enabled is True


def test_server_env_config_without_watchdog_parses_and_renders_unchanged(
    tmp_path: Path,
) -> None:
    config = _server()
    assert config.watchdog is None
    assert "watchdog" not in config.model_dump(mode="json")
    assert "watchdog" not in config.model_dump(mode="json", exclude_none=True)

    rendered = yaml.safe_load(render_install_yaml(InstallConfig(server=config)))
    assert "watchdog" not in rendered["server"]

    normalized = yaml.safe_load(
        render_normalized_install_yaml(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                },
            }
        )
    )
    assert "watchdog" not in normalized["server"]

    path = tmp_path / "legacy.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    loaded = load_install_config(path)
    assert loaded.server.watchdog is None
    rewritten = tmp_path / "rewritten.yaml"
    write_install_config(rewritten, loaded)
    raw = yaml.safe_load(rewritten.read_text(encoding="utf-8"))
    assert "watchdog" not in raw["server"]


def test_watchdog_config_round_trips_install_yaml(tmp_path: Path) -> None:
    secret_path = _write_secret(tmp_path / "heartbeat.secret")
    sequence_file = tmp_path / "sequence.json"
    config = _server(
        watchdog=_enabled_watchdog(secret_path, sequence_file),
    )
    install = InstallConfig(server=config)
    path = tmp_path / "config.yaml"
    write_install_config(path, install)

    loaded = load_install_config(path)
    assert loaded == install
    assert loaded.server.watchdog is not None
    assert loaded.server.watchdog.enabled is True
    assert loaded.server.watchdog.heartbeat_interval_seconds == 30
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["server"]["watchdog"]["heartbeat_url"] == ORIGIN + "/heartbeat"
    assert raw["server"]["watchdog"]["instance_id"] == INSTANCE_ID
    assert raw["server"]["watchdog"]["heartbeat_secret_ref"] == str(secret_path)
    assert raw["server"]["watchdog"]["sequence_file"] == str(sequence_file)


def test_build_watchdog_emitter_returns_none_when_disabled_or_unconfigured(
    tmp_path: Path,
) -> None:
    secret_path = _write_secret(tmp_path / "heartbeat.secret")

    assert build_watchdog_emitter(_server()) is None
    disabled = _server(
        watchdog={
            "enabled": False,
            "heartbeat_url": ORIGIN + "/heartbeat",
            "heartbeat_secret_ref": str(secret_path),
        }
    )
    assert build_watchdog_emitter(disabled) is None


def test_build_watchdog_emitter_builds_configured_emitter(tmp_path: Path) -> None:
    secret_path = _write_secret(tmp_path / "heartbeat.secret")
    sequence_file = tmp_path / "sequence.json"
    watchdog = _enabled_watchdog(secret_path, sequence_file)
    watchdog["instance_id"] = "assistant-07"
    watchdog["heartbeat_interval_seconds"] = 15
    server_config = _server(watchdog=watchdog)
    captured: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200, json={"status": "accepted"})

    emitter = build_watchdog_emitter(
        server_config, transport=httpx2.MockTransport(handler)
    )
    assert isinstance(emitter, HeartbeatEmitter)
    result = asyncio.run(emitter.emit())
    assert result.delivered is True
    assert result.sequence == 1
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == ORIGIN + "/heartbeat"
    assert verify_signature(
        SECRET_BYTES,
        request.content,
        request.headers[HEARTBEAT_SIGNATURE_HEADER],
    )
    payload = json.loads(request.content)
    assert payload["instance_id"] == "assistant-07"
    assert sequence_file.is_file()
