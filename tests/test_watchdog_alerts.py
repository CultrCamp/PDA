import asyncio
import json
import logging
from datetime import UTC, datetime

import httpx2
import pytest

from pda_watchdog.alerts import (
    AlertDeliveryResult,
    AlertKind,
    WebhookAlertChannel,
    build_alert_event,
    encode_alert_event,
)
from pda_watchdog.config import WatchdogConfig
from pda_watchdog.detector import HeartbeatMonitor
from pda_watchdog.emitter import (
    HeartbeatEmitter,
    SequenceFileError,
)
from pda_watchdog.protocol import (
    ALERT_SIGNATURE_HEADER,
    HEARTBEAT_SIGNATURE_HEADER,
    Heartbeat,
    verify_signature,
)
from pda_watchdog.server import create_app
from pda_watchdog.state import MonitorState, WatchdogStateStore

T0 = datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)
HEARTBEAT_SECRET = bytes(range(32))
ALERT_SECRET = bytes(range(32, 64))
ALERT_URL = "https://alerts.example.test/hook"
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


def failure_event():
    return build_alert_event(
        AlertKind.FAILURE,
        instance_id="assistant-01",
        occurred_at=T0,
        threshold_seconds=180,
    )


def test_alert_events_are_cause_neutral_and_distinct():
    failure = failure_event()
    recovery = build_alert_event(
        AlertKind.RECOVERY,
        instance_id="assistant-01",
        occurred_at=T0,
        last_seen=T0,
    )
    assert failure.kind is AlertKind.FAILURE
    assert failure.severity.value == "CRITICAL"
    assert recovery.kind is AlertKind.RECOVERY
    assert recovery.severity.value == "INFO"
    assert failure.event_id != recovery.event_id
    assert len(failure.event_id) == 32
    assert "180" in failure.message
    for event in (failure, recovery):
        assert "원인 미확인" in event.message
        assert "호스트 중단" in event.message
        assert "인터넷" in event.message
        assert "양측 네트워크 경로 제한" in event.message
        assert "단정할 수 없습니다" in event.message
    payload = json.loads(encode_alert_event(failure))
    assert payload["schema_version"] == 1
    assert payload["event_id"] == failure.event_id
    assert payload["kind"] == "failure"
    assert payload["severity"] == "CRITICAL"


def test_webhook_alert_channel_rejects_insecure_configuration():
    with pytest.raises(ValueError):
        WebhookAlertChannel("http://alerts.example.test/hook", ALERT_SECRET)
    with pytest.raises(ValueError):
        WebhookAlertChannel("https://user:pass@alerts.example.test/hook", ALERT_SECRET)
    with pytest.raises(ValueError):
        WebhookAlertChannel(ALERT_URL, b"short")
    with pytest.raises(ValueError):
        WebhookAlertChannel(ALERT_URL, ALERT_SECRET, timeout_seconds=0)
    with pytest.raises(ValueError):
        WebhookAlertChannel(ALERT_URL, ALERT_SECRET, max_retries=-1)
    with pytest.raises(ValueError):
        WebhookAlertChannel(ALERT_URL, ALERT_SECRET, retry_backoff_seconds=-1)


def test_webhook_alert_channel_signs_and_delivers():
    event = failure_event()
    captured = []

    def handler(request):
        captured.append(request)
        return httpx2.Response(200, json={"ok": True})

    channel = WebhookAlertChannel(
        ALERT_URL,
        ALERT_SECRET,
        transport=httpx2.MockTransport(handler),
        retry_backoff_seconds=0,
    )
    result = asyncio.run(channel.send(event))
    assert result.delivered is True
    assert result.attempts == 1
    assert result.status_code == 200
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == ALERT_URL
    signature = request.headers[ALERT_SIGNATURE_HEADER]
    assert verify_signature(ALERT_SECRET, request.content, signature)
    assert request.headers["X-PDA-Alert-Id"] == event.event_id
    payload = json.loads(request.content)
    assert payload["event_id"] == event.event_id
    assert payload["kind"] == "failure"
    assert payload["severity"] == "CRITICAL"
    assert payload["message"] == event.message
    assert ALERT_SECRET not in request.content
    assert ALERT_SECRET.decode("latin-1") not in request.content.decode(
        "utf-8", errors="ignore"
    )


def test_webhook_alert_channel_treats_redirect_as_failure_without_following():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(
            302, headers={"Location": "https://elsewhere.example.test/hook"}
        )

    channel = WebhookAlertChannel(
        ALERT_URL,
        ALERT_SECRET,
        transport=httpx2.MockTransport(handler),
        retry_backoff_seconds=0,
    )
    result = asyncio.run(channel.send(failure_event()))
    assert result.delivered is False
    assert result.attempts == 1
    assert result.status_code == 302
    assert result.error == "http_302"
    assert len(calls) == 1


def test_webhook_alert_channel_retries_transient_statuses_with_same_event_id():
    responses = [500, 429, 200]
    captured = []
    delays = []

    def handler(request):
        captured.append(request)
        status = responses.pop(0)
        return httpx2.Response(status)

    async def fake_sleep(seconds):
        delays.append(seconds)

    channel = WebhookAlertChannel(
        ALERT_URL,
        ALERT_SECRET,
        max_retries=3,
        retry_backoff_seconds=0.5,
        transport=httpx2.MockTransport(handler),
        sleep=fake_sleep,
    )
    event = failure_event()
    result = asyncio.run(channel.send(event))
    assert result.delivered is True
    assert result.attempts == 3
    assert result.status_code == 200
    assert len(captured) == 3
    assert len({request.content for request in captured}) == 1
    signatures = {request.headers[ALERT_SIGNATURE_HEADER] for request in captured}
    assert len(signatures) == 1
    assert delays == [0.5, 1.0]
    payload = json.loads(captured[0].content)
    assert payload["event_id"] == event.event_id


def test_webhook_alert_channel_retries_network_errors():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx2.ConnectError("boom")
        return httpx2.Response(200)

    async def fake_sleep(seconds):
        return None

    channel = WebhookAlertChannel(
        ALERT_URL,
        ALERT_SECRET,
        max_retries=1,
        retry_backoff_seconds=0.1,
        transport=httpx2.MockTransport(handler),
        sleep=fake_sleep,
    )
    result = asyncio.run(channel.send(failure_event()))
    assert result.delivered is True
    assert result.attempts == 2
    assert len(calls) == 2


def test_webhook_alert_channel_exhausts_bounded_retries():
    calls = []
    delays = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(503)

    async def fake_sleep(seconds):
        delays.append(seconds)

    channel = WebhookAlertChannel(
        ALERT_URL,
        ALERT_SECRET,
        max_retries=2,
        retry_backoff_seconds=0.5,
        transport=httpx2.MockTransport(handler),
        sleep=fake_sleep,
    )
    result = asyncio.run(channel.send(failure_event()))
    assert result.delivered is False
    assert result.attempts == 3
    assert result.status_code == 503
    assert result.error == "http_503"
    assert len(calls) == 3
    assert delays == [0.5, 1.0]


def test_webhook_alert_channel_does_not_retry_client_errors():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(400)

    channel = WebhookAlertChannel(
        ALERT_URL,
        ALERT_SECRET,
        max_retries=3,
        transport=httpx2.MockTransport(handler),
        retry_backoff_seconds=0,
    )
    result = asyncio.run(channel.send(failure_event()))
    assert result.delivered is False
    assert result.attempts == 1
    assert result.status_code == 400
    assert result.error == "http_400"
    assert len(calls) == 1


def test_webhook_alert_channel_does_not_log_secret(caplog):
    secret = b"alert-secret-value-for-testing-1234"
    caplog.set_level(logging.WARNING)

    def handler(request):
        return httpx2.Response(500)

    channel = WebhookAlertChannel(
        ALERT_URL,
        secret,
        max_retries=1,
        retry_backoff_seconds=0,
        transport=httpx2.MockTransport(handler),
    )
    result = asyncio.run(channel.send(failure_event()))
    assert result.delivered is False
    assert secret.decode("ascii") not in caplog.text
    assert secret.decode("ascii") not in str(result)


def test_emitter_rejects_insecure_configuration(tmp_path):
    sequence_file = tmp_path / "sequence.json"
    with pytest.raises(ValueError):
        HeartbeatEmitter(
            "http://watchdog.example.test/heartbeat",
            "assistant-01",
            HEARTBEAT_SECRET,
            sequence_file,
        )
    with pytest.raises(ValueError):
        HeartbeatEmitter(
            ORIGIN + "/heartbeat", "bad id", HEARTBEAT_SECRET, sequence_file
        )
    with pytest.raises(ValueError):
        HeartbeatEmitter(ORIGIN + "/heartbeat", "assistant-01", b"short", sequence_file)
    with pytest.raises(ValueError):
        HeartbeatEmitter(
            ORIGIN + "/heartbeat",
            "assistant-01",
            HEARTBEAT_SECRET,
            sequence_file,
            timeout_seconds=0,
        )


def test_emitter_signs_five_field_heartbeats_and_persists_sequence(tmp_path):
    sequence_file = tmp_path / "sequence.json"
    captured = []

    def handler(request):
        captured.append(request)
        return httpx2.Response(200, json={"status": "accepted"})

    clock = MutableClock()
    nonces = iter(["0123456789abcdef", "fedcba9876543210"])
    emitter = HeartbeatEmitter(
        ORIGIN + "/heartbeat",
        "assistant-01",
        HEARTBEAT_SECRET,
        sequence_file,
        clock=clock,
        transport=httpx2.MockTransport(handler),
        nonce_factory=lambda: next(nonces),
    )

    async def scenario():
        first = await emitter.emit()
        second = await emitter.emit()
        assert first.delivered is True
        assert first.sequence == 1
        assert second.delivered is True
        assert second.sequence == 2

    asyncio.run(scenario())
    assert len(captured) == 2
    payloads = []
    for request in captured:
        assert str(request.url) == ORIGIN + "/heartbeat"
        assert verify_signature(
            HEARTBEAT_SECRET,
            request.content,
            request.headers[HEARTBEAT_SIGNATURE_HEADER],
        )
        payload = json.loads(request.content)
        assert set(payload) == {
            "instance_id",
            "schema_version",
            "sequence",
            "timestamp",
            "nonce",
        }
        heartbeat = Heartbeat.model_validate(payload)
        assert heartbeat.instance_id == "assistant-01"
        assert heartbeat.timestamp == T0
        payloads.append(payload)
    assert [payload["sequence"] for payload in payloads] == [1, 2]
    assert [payload["nonce"] for payload in payloads] == [
        "0123456789abcdef",
        "fedcba9876543210",
    ]
    stored = json.loads(sequence_file.read_text(encoding="utf-8"))
    assert stored == {"schema_version": 1, "last_sequence": 2}

    third = asyncio.run(
        HeartbeatEmitter(
            ORIGIN + "/heartbeat",
            "assistant-01",
            HEARTBEAT_SECRET,
            sequence_file,
            clock=clock,
            transport=httpx2.MockTransport(handler),
        ).emit()
    )
    assert third.delivered is True
    assert third.sequence == 3
    assert len(captured) == 3
    assert verify_signature(
        HEARTBEAT_SECRET,
        captured[2].content,
        captured[2].headers[HEARTBEAT_SIGNATURE_HEADER],
    )


def test_emitter_advances_sequence_when_delivery_fails(tmp_path):
    sequence_file = tmp_path / "sequence.json"
    responses = [500, 200]

    def handler(request):
        return httpx2.Response(responses.pop(0))

    emitter = HeartbeatEmitter(
        ORIGIN + "/heartbeat",
        "assistant-01",
        HEARTBEAT_SECRET,
        sequence_file,
        clock=MutableClock(),
        transport=httpx2.MockTransport(handler),
    )

    async def scenario():
        first = await emitter.emit()
        assert first.delivered is False
        assert first.sequence == 1
        assert first.error == "http_500"
        second = await emitter.emit()
        assert second.delivered is True
        assert second.sequence == 2

    asyncio.run(scenario())
    stored = json.loads(sequence_file.read_text(encoding="utf-8"))
    assert stored["last_sequence"] == 2


def test_emitter_returns_failure_on_network_error_and_consumes_sequence(tmp_path):
    sequence_file = tmp_path / "sequence.json"
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx2.ConnectError("boom")
        return httpx2.Response(200)

    emitter = HeartbeatEmitter(
        ORIGIN + "/heartbeat",
        "assistant-01",
        HEARTBEAT_SECRET,
        sequence_file,
        clock=MutableClock(),
        transport=httpx2.MockTransport(handler),
    )

    async def scenario():
        first = await emitter.emit()
        assert first.delivered is False
        assert first.sequence == 1
        assert first.error == "network_error"
        second = await emitter.emit()
        assert second.delivered is True
        assert second.sequence == 2

    asyncio.run(scenario())


def test_emitter_treats_redirect_as_failure_without_following(tmp_path):
    sequence_file = tmp_path / "sequence.json"
    calls = []

    def handler(request):
        calls.append(request)
        return httpx2.Response(
            302, headers={"Location": "https://elsewhere.example.test/heartbeat"}
        )

    emitter = HeartbeatEmitter(
        ORIGIN + "/heartbeat",
        "assistant-01",
        HEARTBEAT_SECRET,
        sequence_file,
        clock=MutableClock(),
        transport=httpx2.MockTransport(handler),
    )
    result = asyncio.run(emitter.emit())
    assert result.delivered is False
    assert result.status_code == 302
    assert result.error == "http_302"
    assert len(calls) == 1


def test_emitter_corrupt_sequence_file_fails_closed(tmp_path):
    sequence_file = tmp_path / "sequence.json"
    sequence_file.write_text("{not-json", encoding="utf-8")
    emitter = HeartbeatEmitter(
        ORIGIN + "/heartbeat",
        "assistant-01",
        HEARTBEAT_SECRET,
        sequence_file,
        clock=MutableClock(),
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200)),
    )
    with pytest.raises(SequenceFileError):
        asyncio.run(emitter.emit())
    assert sequence_file.read_text(encoding="utf-8") == "{not-json"

    sequence_file.write_text(
        json.dumps({"schema_version": 1, "last_sequence": -1}), encoding="utf-8"
    )
    with pytest.raises(SequenceFileError):
        asyncio.run(emitter.emit())


def test_emitter_and_watchdog_server_interoperate(tmp_path):
    clock = MutableClock()
    config = WatchdogConfig(
        instance_id="assistant-01",
        expected_interval_seconds=60,
        miss_threshold=3,
        heartbeat_secret_ref=tmp_path / "heartbeat.secret",
        alert_secret_ref=tmp_path / "alert.secret",
        alert_webhook_url=ALERT_URL,
        state_file=tmp_path / "state.json",
    )
    store = WatchdogStateStore(config.state_file, clock=clock)
    channel = RecordingChannel()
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
        heartbeat_secret=HEARTBEAT_SECRET,
    )
    emitter = HeartbeatEmitter(
        ORIGIN + "/heartbeat",
        "assistant-01",
        HEARTBEAT_SECRET,
        tmp_path / "sequence.json",
        clock=clock,
        transport=httpx2.ASGITransport(app=app),
    )

    async def scenario():
        first = await emitter.emit()
        assert first.delivered is True
        assert first.sequence == 1
        state = store.load()
        assert state.state is MonitorState.HEALTHY
        assert state.last_seen == T0
        assert state.last_sequence == 1

        second = await emitter.emit()
        assert second.delivered is True
        assert second.sequence == 2
        assert store.load().last_sequence == 2

    asyncio.run(scenario())
    assert channel.events == []
