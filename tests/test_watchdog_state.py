import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from pda_watchdog.alerts import AlertDeliveryResult, AlertEvent
from pda_watchdog.detector import HeartbeatMonitor
from pda_watchdog.protocol import Heartbeat
from pda_watchdog.state import (
    HeartbeatRejected,
    MonitorState,
    WatchdogStateError,
    WatchdogStateStore,
)

T0 = datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)


class MutableClock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


class RecordingChannel:
    def __init__(self):
        self.events = []
        self.fail = False

    async def send(self, event):
        if self.fail:
            raise RuntimeError("alert channel unavailable")
        self.events.append(event)
        return AlertDeliveryResult(delivered=True, attempts=1, status_code=200)


def make_heartbeat(sequence=1, nonce="0123456789abcdef", timestamp=None):
    return Heartbeat(
        instance_id="assistant-01",
        schema_version=1,
        sequence=sequence,
        timestamp=timestamp or T0,
        nonce=nonce,
    )


def test_initial_state_is_created_and_persisted(tmp_path):
    clock = MutableClock()
    path = tmp_path / "state.json"
    store = WatchdogStateStore(path, clock=clock)
    state = store.load()
    assert state.state is MonitorState.INITIALIZING
    assert state.started_at == T0
    assert state.last_seen is None
    assert state.last_sequence == 0
    assert state.nonces == {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert raw["state"] == "initializing"


def test_state_persists_across_store_instances(tmp_path):
    clock = MutableClock()
    path = tmp_path / "state.json"
    store = WatchdogStateStore(path, clock=clock)
    heartbeat = make_heartbeat()
    store.accept_heartbeat(
        heartbeat, now=T0 + timedelta(seconds=5), nonce_ttl_seconds=60
    )

    reloaded = WatchdogStateStore(path, clock=clock).load()
    assert reloaded.last_seen == T0 + timedelta(seconds=5)
    assert reloaded.last_sequence == 1
    assert reloaded.nonces["0123456789abcdef"] == T0 + timedelta(seconds=65)


def test_accept_heartbeat_prunes_expired_nonces(tmp_path):
    clock = MutableClock()
    store = WatchdogStateStore(tmp_path / "state.json", clock=clock)
    store.accept_heartbeat(
        make_heartbeat(sequence=1, nonce="a" * 16),
        now=T0,
        nonce_ttl_seconds=60,
    )
    updated = store.accept_heartbeat(
        make_heartbeat(sequence=2, nonce="b" * 16),
        now=T0 + timedelta(seconds=61),
        nonce_ttl_seconds=60,
    )
    assert set(updated.nonces) == {"b" * 16}
    assert updated.last_sequence == 2
    assert updated.last_seen == T0 + timedelta(seconds=61)


def test_replayed_nonce_is_rejected_without_state_change(tmp_path):
    path = tmp_path / "state.json"
    store = WatchdogStateStore(path, clock=MutableClock())
    store.accept_heartbeat(
        make_heartbeat(sequence=1, nonce="a" * 16),
        now=T0,
        nonce_ttl_seconds=60,
    )
    before = path.read_text(encoding="utf-8")
    with pytest.raises(HeartbeatRejected) as exc_info:
        store.accept_heartbeat(
            make_heartbeat(sequence=2, nonce="a" * 16),
            now=T0 + timedelta(seconds=1),
            nonce_ttl_seconds=60,
        )
    assert exc_info.value.code == "replayed_nonce"
    assert path.read_text(encoding="utf-8") == before
    state = store.load()
    assert state.last_sequence == 1
    assert state.last_seen == T0


def test_stale_sequence_is_rejected_without_state_change(tmp_path):
    path = tmp_path / "state.json"
    store = WatchdogStateStore(path, clock=MutableClock())
    store.accept_heartbeat(
        make_heartbeat(sequence=5, nonce="a" * 16),
        now=T0,
        nonce_ttl_seconds=60,
    )
    before = path.read_text(encoding="utf-8")
    for sequence, nonce in ((5, "b" * 16), (4, "c" * 16)):
        with pytest.raises(HeartbeatRejected) as exc_info:
            store.accept_heartbeat(
                make_heartbeat(sequence=sequence, nonce=nonce),
                now=T0 + timedelta(seconds=1),
                nonce_ttl_seconds=60,
            )
        assert exc_info.value.code == "stale_sequence"
        assert path.read_text(encoding="utf-8") == before


def test_nonce_is_checked_before_sequence(tmp_path):
    store = WatchdogStateStore(tmp_path / "state.json", clock=MutableClock())
    store.accept_heartbeat(
        make_heartbeat(sequence=5, nonce="a" * 16),
        now=T0,
        nonce_ttl_seconds=60,
    )
    with pytest.raises(HeartbeatRejected) as exc_info:
        store.accept_heartbeat(
            make_heartbeat(sequence=4, nonce="a" * 16),
            now=T0 + timedelta(seconds=1),
            nonce_ttl_seconds=60,
        )
    assert exc_info.value.code == "replayed_nonce"


def test_expired_nonce_can_be_reused_with_newer_sequence(tmp_path):
    store = WatchdogStateStore(tmp_path / "state.json", clock=MutableClock())
    store.accept_heartbeat(
        make_heartbeat(sequence=1, nonce="a" * 16),
        now=T0,
        nonce_ttl_seconds=10,
    )
    updated = store.accept_heartbeat(
        make_heartbeat(sequence=2, nonce="a" * 16),
        now=T0 + timedelta(seconds=11),
        nonce_ttl_seconds=10,
    )
    assert updated.last_sequence == 2


def test_atomic_replace_failure_preserves_state_and_cleans_temp_file(
    tmp_path, monkeypatch
):
    path = tmp_path / "state.json"
    store = WatchdogStateStore(path, clock=MutableClock())
    store.accept_heartbeat(
        make_heartbeat(sequence=1, nonce="a" * 16),
        now=T0,
        nonce_ttl_seconds=60,
    )
    before = path.read_text(encoding="utf-8")

    def fail_replace(source, destination):
        raise OSError("replace failed")

    monkeypatch.setattr("pda_watchdog.state.os.replace", fail_replace)
    with pytest.raises(OSError):
        store.accept_heartbeat(
            make_heartbeat(sequence=2, nonce="b" * 16),
            now=T0 + timedelta(seconds=1),
            nonce_ttl_seconds=60,
        )
    assert path.read_text(encoding="utf-8") == before
    assert [entry.name for entry in tmp_path.iterdir()] == ["state.json"]


def test_corrupt_state_file_fails_closed(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not-json", encoding="utf-8")
    store = WatchdogStateStore(path, clock=MutableClock())
    with pytest.raises(WatchdogStateError):
        store.load()
    assert path.read_text(encoding="utf-8") == "{not-json"

    path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "state": "healthy",
                "started_at": T0.isoformat(),
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(WatchdogStateError):
        store.load()


def test_mark_alerting_transitions_once_after_threshold(tmp_path):
    store = WatchdogStateStore(tmp_path / "state.json", clock=MutableClock())
    threshold = 180.0
    assert (
        store.mark_alerting(
            now=T0 + timedelta(seconds=179), threshold_seconds=threshold
        )
        is None
    )
    assert store.load().state is MonitorState.INITIALIZING

    updated = store.mark_alerting(
        now=T0 + timedelta(seconds=180), threshold_seconds=threshold
    )
    assert updated is not None
    assert updated.state is MonitorState.ALERTING
    assert (
        store.mark_alerting(
            now=T0 + timedelta(seconds=500), threshold_seconds=threshold
        )
        is None
    )
    assert store.load().state is MonitorState.ALERTING


def test_alerting_reference_uses_last_seen(tmp_path):
    store = WatchdogStateStore(tmp_path / "state.json", clock=MutableClock())
    store.accept_heartbeat(
        make_heartbeat(sequence=1, nonce="a" * 16),
        now=T0 + timedelta(seconds=10),
        nonce_ttl_seconds=60,
    )
    assert store.promote_on_heartbeat() is MonitorState.INITIALIZING
    assert store.load().state is MonitorState.HEALTHY
    assert (
        store.mark_alerting(now=T0 + timedelta(seconds=189), threshold_seconds=180)
        is None
    )
    updated = store.mark_alerting(
        now=T0 + timedelta(seconds=190), threshold_seconds=180
    )
    assert updated is not None
    assert updated.state is MonitorState.ALERTING


def test_promote_on_heartbeat_returns_previous_state_once(tmp_path):
    store = WatchdogStateStore(tmp_path / "state.json", clock=MutableClock())
    assert store.promote_on_heartbeat() is MonitorState.INITIALIZING
    assert store.load().state is MonitorState.HEALTHY
    assert store.promote_on_heartbeat() is None

    store.mark_alerting(now=T0 + timedelta(seconds=180), threshold_seconds=180)
    assert store.load().state is MonitorState.ALERTING
    assert store.promote_on_heartbeat() is MonitorState.ALERTING
    assert store.load().state is MonitorState.HEALTHY
    assert store.promote_on_heartbeat() is None


def test_monitor_emits_single_failure_and_single_recovery(tmp_path):
    clock = MutableClock()
    store = WatchdogStateStore(tmp_path / "state.json", clock=clock)
    channel = RecordingChannel()
    monitor = HeartbeatMonitor(
        store,
        channel,
        instance_id="assistant-01",
        expected_interval_seconds=60,
        miss_threshold=3,
        clock=clock,
    )

    async def scenario():
        clock.now = T0 + timedelta(seconds=179)
        assert await monitor.tick() is None
        assert channel.events == []

        clock.now = T0 + timedelta(seconds=180)
        failure = await monitor.tick()
        assert failure is not None
        assert failure.kind.value == "failure"
        assert failure.severity.value == "CRITICAL"
        assert store.load().state is MonitorState.ALERTING
        assert len(channel.events) == 1

        clock.now = T0 + timedelta(seconds=900)
        assert await monitor.tick() is None
        assert len(channel.events) == 1

        store.accept_heartbeat(
            make_heartbeat(
                sequence=1,
                nonce="a" * 16,
                timestamp=clock.now,
            ),
            now=clock.now,
            nonce_ttl_seconds=300,
        )
        recovery = await monitor.on_heartbeat_accepted()
        assert recovery is not None
        assert recovery.kind.value == "recovery"
        assert recovery.severity.value == "INFO"
        assert store.load().state is MonitorState.HEALTHY
        assert len(channel.events) == 2

        assert await monitor.on_heartbeat_accepted() is None
        assert len(channel.events) == 2

    asyncio.run(scenario())


def test_monitor_initializing_heartbeat_promotes_without_recovery(tmp_path):
    clock = MutableClock()
    store = WatchdogStateStore(tmp_path / "state.json", clock=clock)
    channel = RecordingChannel()
    monitor = HeartbeatMonitor(
        store,
        channel,
        instance_id="assistant-01",
        expected_interval_seconds=60,
        miss_threshold=3,
        clock=clock,
    )

    async def scenario():
        store.accept_heartbeat(
            make_heartbeat(sequence=1, nonce="a" * 16),
            now=T0,
            nonce_ttl_seconds=300,
        )
        assert await monitor.on_heartbeat_accepted() is None
        assert store.load().state is MonitorState.HEALTHY
        assert channel.events == []

    asyncio.run(scenario())


def test_monitor_alert_messages_are_cause_neutral(tmp_path):
    clock = MutableClock()
    store = WatchdogStateStore(tmp_path / "state.json", clock=clock)
    channel = RecordingChannel()
    monitor = HeartbeatMonitor(
        store,
        channel,
        instance_id="assistant-01",
        expected_interval_seconds=60,
        miss_threshold=3,
        clock=clock,
    )

    async def scenario():
        clock.now = T0 + timedelta(seconds=180)
        failure = await monitor.tick()
        assert failure is not None
        store.accept_heartbeat(
            make_heartbeat(sequence=1, nonce="a" * 16, timestamp=clock.now),
            now=clock.now,
            nonce_ttl_seconds=300,
        )
        recovery = await monitor.on_heartbeat_accepted()
        assert recovery is not None
        for event in (failure, recovery):
            assert "원인 미확인" in event.message
            assert "호스트 중단" in event.message
            assert "인터넷" in event.message
            assert "양측 네트워크 경로 제한" in event.message
            assert "단정할 수 없습니다" in event.message

    asyncio.run(scenario())


def test_monitor_send_failure_does_not_duplicate_transition(tmp_path):
    clock = MutableClock()
    store = WatchdogStateStore(tmp_path / "state.json", clock=clock)
    channel = RecordingChannel()
    channel.fail = True
    monitor = HeartbeatMonitor(
        store,
        channel,
        instance_id="assistant-01",
        expected_interval_seconds=60,
        miss_threshold=3,
        clock=clock,
    )

    async def scenario():
        clock.now = T0 + timedelta(seconds=180)
        first = await monitor.tick()
        assert first is not None
        assert store.load().state is MonitorState.ALERTING
        clock.now = T0 + timedelta(seconds=300)
        assert await monitor.tick() is None
        assert channel.events == []

    asyncio.run(scenario())


def test_failed_alert_is_persisted_and_retried_on_next_tick(tmp_path):
    clock = MutableClock()
    store = WatchdogStateStore(tmp_path / "state.json", clock=clock)
    channel = RecordingChannel()
    channel.fail = True
    monitor = HeartbeatMonitor(
        store,
        channel,
        instance_id="assistant-01",
        expected_interval_seconds=60,
        miss_threshold=3,
        clock=clock,
    )

    async def scenario():
        clock.now = T0 + timedelta(seconds=180)
        failure = await monitor.tick()
        assert failure is not None
        pending = store.load().pending_alerts
        assert len(pending) == 1
        assert pending[0]["event_id"] == failure.event_id
        stored = AlertEvent.model_validate(pending[0])
        assert stored.event_id == failure.event_id
        assert stored.occurred_at == failure.occurred_at
        assert channel.events == []

        clock.now = T0 + timedelta(seconds=240)
        assert await monitor.tick() is None
        assert channel.events == []
        assert len(store.load().pending_alerts) == 1

        channel.fail = False
        assert await monitor.tick() is None
        assert [event.event_id for event in channel.events] == [failure.event_id]
        assert channel.events[0].occurred_at == failure.occurred_at
        assert store.load().pending_alerts == []

    asyncio.run(scenario())


def test_persisted_pending_alert_is_delivered_after_restart(tmp_path):
    clock = MutableClock()
    path = tmp_path / "state.json"
    store = WatchdogStateStore(path, clock=clock)
    failing_channel = RecordingChannel()
    failing_channel.fail = True
    monitor = HeartbeatMonitor(
        store,
        failing_channel,
        instance_id="assistant-01",
        expected_interval_seconds=60,
        miss_threshold=3,
        clock=clock,
    )

    async def first_process():
        clock.now = T0 + timedelta(seconds=180)
        return await monitor.tick()

    failure = asyncio.run(first_process())
    assert failure is not None
    assert store.load().pending_alerts[0]["event_id"] == failure.event_id

    restarted_store = WatchdogStateStore(path, clock=clock)
    channel = RecordingChannel()
    restarted = HeartbeatMonitor(
        restarted_store,
        channel,
        instance_id="assistant-01",
        expected_interval_seconds=60,
        miss_threshold=3,
        clock=clock,
    )

    async def second_process():
        assert await restarted.tick() is None

    asyncio.run(second_process())
    assert [event.event_id for event in channel.events] == [failure.event_id]
    assert restarted_store.load().pending_alerts == []


def test_slow_failure_then_heartbeat_delivers_in_fifo_order(tmp_path):
    clock = MutableClock()
    store = WatchdogStateStore(tmp_path / "state.json", clock=clock)
    sent = []

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        class SlowChannel:
            async def send(self, event):
                if not started.is_set():
                    started.set()
                    await release.wait()
                sent.append(event)
                return AlertDeliveryResult(delivered=True, attempts=1, status_code=200)

        monitor = HeartbeatMonitor(
            store,
            SlowChannel(),
            instance_id="assistant-01",
            expected_interval_seconds=60,
            miss_threshold=3,
            clock=clock,
        )

        clock.now = T0 + timedelta(seconds=180)
        failure_task = asyncio.create_task(monitor.tick())
        await started.wait()
        clock.now = T0 + timedelta(seconds=181)
        store.accept_heartbeat(
            make_heartbeat(sequence=1, nonce="a" * 16, timestamp=clock.now),
            now=clock.now,
            nonce_ttl_seconds=300,
        )
        recovery_task = asyncio.create_task(monitor.on_heartbeat_accepted())
        for _ in range(100):
            if len(store.load().pending_alerts) == 2:
                break
            await asyncio.sleep(0)
        assert [item["kind"] for item in store.load().pending_alerts] == [
            "failure",
            "recovery",
        ]
        release.set()
        failure = await failure_task
        recovery = await recovery_task
        assert failure is not None
        assert recovery is not None

    asyncio.run(scenario())
    assert [event.kind.value for event in sent] == ["failure", "recovery"]
    assert store.load().pending_alerts == []
