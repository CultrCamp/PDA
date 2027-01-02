import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest

from pda_watchdog.alerts import AlertDeliveryResult
from pda_watchdog.config import WatchdogConfig
from pda_watchdog.detector import HeartbeatMonitor
from pda_watchdog.protocol import Heartbeat, encode_heartbeat, sign_body
from pda_watchdog.server import create_app
from pda_watchdog.state import MonitorState, WatchdogStateStore

T0 = datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)
SECRET = bytes(range(32))
ORIGIN = "https://watchdog.example.test"


class MutableClock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


class RecordingChannel:
    def __init__(self):
        self.events = []

    async def send(self, event):
        self.events.append(event)
        return AlertDeliveryResult(delivered=True, attempts=1, status_code=200)


@dataclass
class Harness:
    app: Any
    store: WatchdogStateStore
    monitor: HeartbeatMonitor
    channel: RecordingChannel
    clock: MutableClock
    config: WatchdogConfig


def build_harness(
    base_dir: Path,
    *,
    trust_proxy_tls_header: bool = False,
    expected_interval_seconds: float = 60.0,
    miss_threshold: int = 3,
    timestamp_window_seconds: float = 120.0,
    nonce_ttl_seconds: float = 300.0,
    clock: MutableClock | None = None,
    channel: RecordingChannel | None = None,
) -> Harness:
    base_dir.mkdir(parents=True, exist_ok=True)
    clock = clock or MutableClock()
    channel = channel or RecordingChannel()
    config = WatchdogConfig(
        instance_id="assistant-01",
        expected_interval_seconds=expected_interval_seconds,
        miss_threshold=miss_threshold,
        timestamp_window_seconds=timestamp_window_seconds,
        nonce_ttl_seconds=nonce_ttl_seconds,
        heartbeat_secret_ref=base_dir / "heartbeat.secret",
        alert_secret_ref=base_dir / "alert.secret",
        alert_webhook_url="https://alerts.example.test/hook",
        state_file=base_dir / "state.json",
        trust_proxy_tls_header=trust_proxy_tls_header,
    )
    store = WatchdogStateStore(config.state_file, clock=clock)
    monitor = HeartbeatMonitor(
        store,
        channel,
        instance_id=config.instance_id,
        expected_interval_seconds=config.expected_interval_seconds,
        miss_threshold=config.miss_threshold,
        clock=clock,
    )
    app = create_app(
        config,
        store=store,
        monitor=monitor,
        heartbeat_secret=SECRET,
    )
    return Harness(
        app=app,
        store=store,
        monitor=monitor,
        channel=channel,
        clock=clock,
        config=config,
    )


def make_heartbeat(
    *,
    sequence=1,
    nonce="0123456789abcdef",
    timestamp=None,
    instance_id="assistant-01",
):
    return Heartbeat(
        instance_id=instance_id,
        schema_version=1,
        sequence=sequence,
        timestamp=timestamp or T0,
        nonce=nonce,
    )


def signed_request(heartbeat, *, secret=SECRET):
    body = encode_heartbeat(heartbeat)
    return body, {
        "Content-Type": "application/json",
        "X-PDA-Signature": sign_body(secret, body),
    }


async def post_heartbeat(
    harness,
    body,
    headers=None,
    *,
    base_url=ORIGIN,
    extra_headers=None,
):
    merged = dict(headers or {})
    if extra_headers:
        merged.update(extra_headers)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=harness.app), base_url=base_url
    ) as client:
        return await client.post("/heartbeat", content=body, headers=merged)


def test_accepts_valid_signed_heartbeat_and_updates_state(tmp_path):
    harness = build_harness(tmp_path)
    body, headers = signed_request(make_heartbeat())

    async def scenario():
        response = await post_heartbeat(harness, body, headers)
        assert response.status_code == 200, response.text
        assert response.json() == {"status": "accepted"}
        assert response.headers["cache-control"] == "no-store"

    asyncio.run(scenario())
    state = harness.store.load()
    assert state.state is MonitorState.HEALTHY
    assert state.last_seen == T0
    assert state.last_sequence == 1
    assert "0123456789abcdef" in state.nonces
    assert harness.channel.events == []


def test_rejects_non_tls_request(tmp_path):
    harness = build_harness(tmp_path)
    body, headers = signed_request(make_heartbeat())

    async def scenario():
        response = await post_heartbeat(
            harness, body, headers, base_url="http://watchdog.example.test"
        )
        assert response.status_code == 400
        assert response.json() == {"error": "tls_required"}

    asyncio.run(scenario())
    state = harness.store.load()
    assert state.state is MonitorState.INITIALIZING
    assert state.last_seen is None
    assert state.last_sequence == 0


def test_proxy_tls_header_is_honored_only_when_trusted(tmp_path):
    untrusted = build_harness(tmp_path / "untrusted", trust_proxy_tls_header=False)
    trusted = build_harness(tmp_path / "trusted", trust_proxy_tls_header=True)
    body, headers = signed_request(make_heartbeat())
    forwarded = {"X-Forwarded-Proto": "https"}

    async def scenario():
        rejected = await post_heartbeat(
            untrusted,
            body,
            headers,
            base_url="http://watchdog.example.test",
            extra_headers=forwarded,
        )
        assert rejected.status_code == 400
        assert rejected.json() == {"error": "tls_required"}

        accepted = await post_heartbeat(
            trusted,
            body,
            headers,
            base_url="http://watchdog.example.test",
            extra_headers=forwarded,
        )
        assert accepted.status_code == 200

        plain = await post_heartbeat(
            trusted,
            body,
            headers,
            base_url="http://watchdog.example.test",
            extra_headers={"X-Forwarded-Proto": "http"},
        )
        assert plain.status_code == 400
        assert plain.json() == {"error": "tls_required"}

        missing = await post_heartbeat(
            trusted, body, headers, base_url="http://watchdog.example.test"
        )
        assert missing.status_code == 400

        chained = await post_heartbeat(
            trusted,
            body,
            headers,
            base_url="http://watchdog.example.test",
            extra_headers={"X-Forwarded-Proto": "https, http"},
        )
        assert chained.status_code == 409
        assert chained.json() == {"error": "replayed_nonce"}

    asyncio.run(scenario())


def test_oversized_body_is_rejected_before_signature(tmp_path):
    harness = build_harness(tmp_path)
    oversized = b"x" * 4097

    async def scenario():
        response = await post_heartbeat(harness, oversized, {})
        assert response.status_code == 413
        assert response.json() == {"error": "payload_too_large"}

    asyncio.run(scenario())
    assert harness.store.load().last_sequence == 0


def test_body_at_exact_size_limit_is_accepted(tmp_path):
    harness = build_harness(tmp_path)
    body, headers = signed_request(make_heartbeat())
    padded = body + b" " * (4096 - len(body))
    assert len(padded) == 4096
    headers["X-PDA-Signature"] = sign_body(SECRET, padded)

    async def scenario():
        response = await post_heartbeat(harness, padded, headers)
        assert response.status_code == 200

    asyncio.run(scenario())
    assert harness.store.load().last_sequence == 1


def test_bad_signature_is_rejected_before_json_parsing(tmp_path):
    harness = build_harness(tmp_path)
    body, headers = signed_request(make_heartbeat())

    async def scenario():
        missing = await post_heartbeat(harness, body, {})
        assert missing.status_code == 401
        assert missing.json() == {"error": "invalid_signature"}

        wrong_secret_body, wrong_secret_headers = signed_request(
            make_heartbeat(), secret=bytes(range(1, 33))
        )
        wrong_secret = await post_heartbeat(
            harness, wrong_secret_body, wrong_secret_headers
        )
        assert wrong_secret.status_code == 401

        tampered = await post_heartbeat(harness, body + b" ", headers)
        assert tampered.status_code == 401

        invalid_json = b"{not-json"
        invalid_headers = {
            "X-PDA-Signature": sign_body(SECRET, invalid_json),
        }
        parsed = await post_heartbeat(harness, invalid_json, invalid_headers)
        assert parsed.status_code == 422
        assert parsed.json() == {"error": "invalid_heartbeat"}

    asyncio.run(scenario())
    assert harness.store.load().last_sequence == 0


@pytest.mark.parametrize(
    "payload",
    [
        {"extra": "field"},
        {"sequence": 0},
        {"nonce": "short"},
        {"schema_version": 2},
        {"instance_id": "bad id"},
        {"timestamp": "not-a-timestamp"},
    ],
)
def test_invalid_schema_is_rejected(tmp_path, payload):
    harness = build_harness(tmp_path)
    data = {
        "instance_id": "assistant-01",
        "schema_version": 1,
        "sequence": 1,
        "timestamp": T0.isoformat(),
        "nonce": "0123456789abcdef",
    }
    data.update(payload)
    body = json.dumps(data, separators=(",", ":")).encode("utf-8")
    headers = {"X-PDA-Signature": sign_body(SECRET, body)}

    async def scenario():
        response = await post_heartbeat(harness, body, headers)
        assert response.status_code == 422
        assert response.json() == {"error": "invalid_heartbeat"}

    asyncio.run(scenario())
    assert harness.store.load().last_sequence == 0


def test_instance_mismatch_is_rejected(tmp_path):
    harness = build_harness(tmp_path)
    body, headers = signed_request(make_heartbeat(instance_id="other-instance"))

    async def scenario():
        response = await post_heartbeat(harness, body, headers)
        assert response.status_code == 403
        assert response.json() == {"error": "instance_mismatch"}

    asyncio.run(scenario())
    assert harness.store.load().last_sequence == 0


def test_timestamp_must_be_within_window(tmp_path):
    harness = build_harness(tmp_path, timestamp_window_seconds=120.0)

    async def scenario():
        past_body, past_headers = signed_request(
            make_heartbeat(
                sequence=1,
                nonce="a" * 16,
                timestamp=T0 - timedelta(seconds=121),
            )
        )
        past = await post_heartbeat(harness, past_body, past_headers)
        assert past.status_code == 400
        assert past.json() == {"error": "stale_timestamp"}

        future_body, future_headers = signed_request(
            make_heartbeat(
                sequence=1,
                nonce="b" * 16,
                timestamp=T0 + timedelta(seconds=121),
            )
        )
        future = await post_heartbeat(harness, future_body, future_headers)
        assert future.status_code == 400
        assert future.json() == {"error": "stale_timestamp"}

        boundary_body, boundary_headers = signed_request(
            make_heartbeat(
                sequence=1,
                nonce="c" * 16,
                timestamp=T0 - timedelta(seconds=120),
            )
        )
        boundary = await post_heartbeat(harness, boundary_body, boundary_headers)
        assert boundary.status_code == 200

    asyncio.run(scenario())


def test_replayed_nonce_then_stale_sequence_then_ttl_expiry(tmp_path):
    harness = build_harness(tmp_path, nonce_ttl_seconds=300.0)

    async def scenario():
        first_body, first_headers = signed_request(
            make_heartbeat(sequence=1, nonce="a" * 16)
        )
        first = await post_heartbeat(harness, first_body, first_headers)
        assert first.status_code == 200

        replay_body, replay_headers = signed_request(
            make_heartbeat(sequence=2, nonce="a" * 16)
        )
        replay = await post_heartbeat(harness, replay_body, replay_headers)
        assert replay.status_code == 409
        assert replay.json() == {"error": "replayed_nonce"}
        assert harness.store.load().last_sequence == 1

        stale_body, stale_headers = signed_request(
            make_heartbeat(sequence=1, nonce="b" * 16)
        )
        stale = await post_heartbeat(harness, stale_body, stale_headers)
        assert stale.status_code == 409
        assert stale.json() == {"error": "stale_sequence"}
        assert harness.store.load().last_sequence == 1

        harness.clock.now = T0 + timedelta(seconds=301)
        expired_body, expired_headers = signed_request(
            make_heartbeat(
                sequence=2,
                nonce="a" * 16,
                timestamp=harness.clock.now,
            )
        )
        expired = await post_heartbeat(harness, expired_body, expired_headers)
        assert expired.status_code == 200

    asyncio.run(scenario())
    state = harness.store.load()
    assert state.last_sequence == 2
    assert state.last_seen == T0 + timedelta(seconds=301)


def test_validation_order_matrix(tmp_path):
    harness = build_harness(tmp_path)

    async def scenario():
        oversized = b"x" * 4097
        tls = await post_heartbeat(
            harness, oversized, {}, base_url="http://watchdog.example.test"
        )
        assert tls.status_code == 400
        assert tls.json() == {"error": "tls_required"}

        size = await post_heartbeat(harness, oversized, {})
        assert size.status_code == 413

        signature = await post_heartbeat(harness, b"{not-json", {})
        assert signature.status_code == 401

        invalid_json = b"{not-json"
        invalid_headers = {"X-PDA-Signature": sign_body(SECRET, invalid_json)}
        schema = await post_heartbeat(harness, invalid_json, invalid_headers)
        assert schema.status_code == 422

        mismatch_body, mismatch_headers = signed_request(
            make_heartbeat(
                instance_id="other-instance",
                timestamp=T0 - timedelta(seconds=1000),
            )
        )
        mismatch = await post_heartbeat(harness, mismatch_body, mismatch_headers)
        assert mismatch.status_code == 403

        accepted_body, accepted_headers = signed_request(
            make_heartbeat(sequence=1, nonce="a" * 16)
        )
        accepted = await post_heartbeat(harness, accepted_body, accepted_headers)
        assert accepted.status_code == 200

        stale_timestamp_body, stale_timestamp_headers = signed_request(
            make_heartbeat(
                sequence=2,
                nonce="a" * 16,
                timestamp=T0 - timedelta(seconds=1000),
            )
        )
        stale_timestamp = await post_heartbeat(
            harness, stale_timestamp_body, stale_timestamp_headers
        )
        assert stale_timestamp.status_code == 400
        assert stale_timestamp.json() == {"error": "stale_timestamp"}

        replay_body, replay_headers = signed_request(
            make_heartbeat(sequence=1, nonce="a" * 16)
        )
        replay = await post_heartbeat(harness, replay_body, replay_headers)
        assert replay.status_code == 409
        assert replay.json() == {"error": "replayed_nonce"}

    asyncio.run(scenario())


def test_rejected_requests_leave_state_file_untouched(tmp_path):
    harness = build_harness(tmp_path)
    harness.store.load()
    state_path = harness.config.state_file
    before = state_path.read_text(encoding="utf-8")
    body, headers = signed_request(make_heartbeat())

    async def scenario():
        assert (
            await post_heartbeat(
                harness, body, headers, base_url="http://watchdog.example.test"
            )
        ).status_code == 400
        assert (await post_heartbeat(harness, b"x" * 4097, {})).status_code == 413
        assert (await post_heartbeat(harness, body, {})).status_code == 401
        mismatch_body, mismatch_headers = signed_request(
            make_heartbeat(instance_id="other-instance")
        )
        assert (
            await post_heartbeat(harness, mismatch_body, mismatch_headers)
        ).status_code == 403
        stale_body, stale_headers = signed_request(
            make_heartbeat(timestamp=T0 - timedelta(seconds=1000))
        )
        assert (
            await post_heartbeat(harness, stale_body, stale_headers)
        ).status_code == 400

    asyncio.run(scenario())
    assert state_path.read_text(encoding="utf-8") == before


def test_alerting_then_recovery_and_repeat_cycle(tmp_path):
    harness = build_harness(tmp_path)
    clock = harness.clock

    async def scenario():
        clock.now = T0 + timedelta(seconds=180)
        failure = await harness.monitor.tick()
        assert failure is not None
        assert failure.severity.value == "CRITICAL"
        assert harness.store.load().state is MonitorState.ALERTING
        assert len(harness.channel.events) == 1

        first_body, first_headers = signed_request(
            make_heartbeat(
                sequence=1,
                nonce="a" * 16,
                timestamp=clock.now,
            )
        )
        first = await post_heartbeat(harness, first_body, first_headers)
        assert first.status_code == 200
        assert harness.store.load().state is MonitorState.HEALTHY
        assert len(harness.channel.events) == 2
        recovery = harness.channel.events[1]
        assert recovery.kind.value == "recovery"
        assert recovery.severity.value == "INFO"

        second_body, second_headers = signed_request(
            make_heartbeat(
                sequence=2,
                nonce="b" * 16,
                timestamp=clock.now,
            )
        )
        second = await post_heartbeat(harness, second_body, second_headers)
        assert second.status_code == 200
        assert len(harness.channel.events) == 2

        clock.now = clock.now + timedelta(seconds=180)
        again = await harness.monitor.tick()
        assert again is not None
        assert len(harness.channel.events) == 3
        assert harness.store.load().state is MonitorState.ALERTING

    asyncio.run(scenario())


def test_health_endpoint_reports_liveness_without_secrets(tmp_path):
    harness = build_harness(tmp_path)

    async def scenario():
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=harness.app), base_url=ORIGIN
        ) as client:
            response = await client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    asyncio.run(scenario())


def test_create_app_rejects_short_heartbeat_secret(tmp_path):
    harness = build_harness(tmp_path)
    with pytest.raises(ValueError):
        create_app(
            harness.config,
            store=harness.store,
            monitor=harness.monitor,
            heartbeat_secret=b"short",
        )


def test_create_app_rejects_identical_heartbeat_and_alert_secrets(tmp_path):
    harness = build_harness(tmp_path)
    with pytest.raises(ValueError):
        create_app(
            harness.config,
            store=harness.store,
            monitor=harness.monitor,
            heartbeat_secret=SECRET,
            alert_secret=SECRET,
        )
