"""Tests for auth and config audit bridge alignment (LOG-31, spec §16-§17)."""

from __future__ import annotations

import asyncio
import io
import json
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_api.setup import SetupSettings, install_setup
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.audit_bridge import (
    AUDIT_BRIDGE_SOURCE,
    should_ignore_for_audit_write,
)
from pda_logging.logging_audit import AuditRecord
from pda_logging.testing import (
    MemoryCaptureSink,
    isolated_trace_context,
    make_trace,
)
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_devices import AuthAuditRecord
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig, write_install_config
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCapabilityView,
    ProviderCreateRecord,
    UsagePolicyConfig,
)
from pda_persistence.retention import (
    InMemoryRetentionStore,
    RetentionConflict,
    RetentionPolicy,
    RetentionService,
)
from pda_persistence.settings import ChatCipher
from pda_persistence.setup_state import InMemorySetupStateStore
from pda_security.audit_bridge import (
    AUTH_POLICY_VERSION,
    AuthAuditBridge,
    ConfigAuditBridge,
    InMemoryAuditStore,
    auth_audit_record,
    config_audit_record,
    diff_config_field_names,
)
from test_auth import Authenticator, fixture, post, setup

ORIGIN = "https://testserver"
PROVIDER_SECRET = "sk-provider-secret-never-in-audit-1234567890"
POSTGRES_SECRET = "postgres-password-never-in-audit-1234567890"


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)


def _configure_capture() -> MemoryCaptureSink:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    return capture


class _FailingAuditStore:
    def __init__(self) -> None:
        self.calls = 0

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        del record, tx, dedup_key
        self.calls += 1
        raise RuntimeError(
            "synthetic audit failure secret=sk-test-secret-1234567890 "
            "/home/alice/private"
        )


def _assert_no_secret_values(serialized: str) -> None:
    assert PROVIDER_SECRET not in serialized
    assert POSTGRES_SECRET not in serialized
    assert "sk-test-secret" not in serialized
    assert "/home/alice" not in serialized


def test_auth_audit_record_carries_required_identity_fields() -> None:
    record = auth_audit_record(
        action="login",
        actor_scope="owner:11111111-1111-1111-1111-111111111111",
        object_ref="session:22222222-2222-2222-2222-222222222222",
        outcome="denied",
        reason="session_missing",
        trace_id="trace-auth-1",
        request_id="req-auth-1",
        metadata={"status_code": 401},
    )

    assert record.domain == "auth"
    assert record.event_id.startswith("auth-")
    assert record.action == "login"
    assert record.actor_scope.startswith("owner:")
    assert record.object_ref.startswith("session:")
    assert record.outcome == "denied"
    assert record.reason == "session_missing"
    assert record.trace_id == "trace-auth-1"
    assert record.request_id == "req-auth-1"
    assert record.policy_version == AUTH_POLICY_VERSION
    assert record.metadata == {"status_code": 401}


def test_config_audit_record_carries_only_field_names_and_versions() -> None:
    record = config_audit_record(
        action="setup_complete",
        actor_scope="owner:11111111-1111-1111-1111-111111111111",
        object_ref="config:install",
        outcome="ok",
        changed_fields=["server.timezone", "providers[0].api_key"],
        previous_version="1",
        new_version="1",
        trace_id="trace-config-1",
        request_id="req-config-1",
    )

    assert record.domain == "config"
    assert record.event_id.startswith("config-")
    assert record.action == "setup_complete"
    assert record.actor_scope.startswith("owner:")
    assert record.object_ref == "config:install"
    assert record.outcome == "ok"
    assert record.trace_id == "trace-config-1"
    assert record.request_id == "req-config-1"
    assert record.policy_version == "1"
    assert record.metadata == {
        "changed_fields": ["server.timezone", "providers[0].api_key"],
        "previous_version": "1",
        "new_version": "1",
    }
    serialized = json.dumps(record.metadata)
    assert "api_key" in serialized
    assert "sk-" not in serialized


def test_diff_config_field_names_reports_names_only() -> None:
    previous = {
        "server": {
            "timezone": "Europe/Berlin",
            "postgres_password": "old-secret-value",
        },
        "providers": [{"endpoint": "https://old.example.test/v1", "api_key": "old"}],
    }
    current = {
        "server": {
            "timezone": "Asia/Seoul",
            "postgres_password": "new-secret-value",
        },
        "providers": [{"endpoint": "https://new.example.test/v1", "api_key": "new"}],
    }

    changed = diff_config_field_names(previous, current)

    assert changed == [
        "providers[0].api_key",
        "providers[0].endpoint",
        "server.postgres_password",
        "server.timezone",
    ]
    serialized = json.dumps(changed)
    assert "old-secret-value" not in serialized
    assert "new-secret-value" not in serialized
    assert "https://" not in serialized


def test_auth_audit_bridge_commits_once_and_bridges_once_without_recursion() -> None:
    capture = _configure_capture()
    bridge = AuthAuditBridge()
    written: list[AuditRecord] = []

    def write(record: AuditRecord) -> str:
        written.append(record)
        return record.event_id

    record = auth_audit_record(
        action="login",
        actor_scope="owner:11111111-1111-1111-1111-111111111111",
        object_ref="resource:42",
        outcome="ok",
        trace_id="trace-auth-bridge",
        request_id="req-auth-bridge",
    )
    result = bridge.record_in_transaction(record, write=write, denied=False)

    assert result.committed is True
    assert written == [record]
    assert bridge.emit_committed(record) is True
    assert bridge.emit_committed(record) is False

    events = capture.find(event="audit.auth.login")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "ok"
    assert event.fields["bridge_depth"] == 1
    assert event.fields["source"] == AUDIT_BRIDGE_SOURCE
    assert event.fields["audit_bridge"] is True
    assert event.fields["actor_scope"] == record.actor_scope
    assert event.fields["object_ref"] == record.object_ref
    assert event.fields["policy_version"] == AUTH_POLICY_VERSION
    assert event.fields["audit_record_id"] == record.event_id
    assert event.trace == {
        "trace_id": "trace-auth-bridge",
        "request_id": "req-auth-bridge",
    }

    # Layer 3: the bridged operational event is ignored by the audit write path,
    # so it cannot create another audit row or another bridge event.
    assert should_ignore_for_audit_write(event) is True
    assert should_ignore_for_audit_write(event.to_dict()) is True
    assert bridge.logging_bridge.emitted_count == 1
    assert bridge.logging_bridge.loop_blocked_count == 0
    assert bridge.logging_bridge.failure_count == 0
    assert len(written) == 1


def test_auth_audit_write_failure_emits_safe_event_and_keeps_denial() -> None:
    capture = _configure_capture()
    bridge = AuthAuditBridge()
    record = auth_audit_record(
        action="session_access",
        actor_scope="anonymous",
        object_ref="auth:request",
        outcome="denied",
        reason="session_missing",
    )

    write_calls: list[AuditRecord] = []

    def failing_write(_record: AuditRecord) -> str:
        write_calls.append(_record)
        raise RuntimeError(
            "synthetic audit failure secret=sk-test-secret-1234567890 "
            "/home/alice/private"
        )

    result = bridge.record_in_transaction(record, write=failing_write, denied=True)

    assert result.committed is False
    # The failed audit write is not retried or re-executed.
    assert len(write_calls) == 1
    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "failed"
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "auth"
    assert event.fields["action"] == "session_access"
    assert event.fields["denied"] is True
    assert capture.find(event="audit.auth.session_access") == []
    _assert_no_secret_values(event.to_json())


def test_auth_denied_request_keeps_denial_when_audit_storage_is_down() -> None:
    capture = _configure_capture()
    app, store, token = fixture()
    trace_id = "trace-auth-denied-down"
    with (
        isolated_trace_context(make_trace(trace_id=trace_id)),
        TestClient(app, base_url=ORIGIN) as client,
    ):
        assert setup(client, token, Authenticator()).status_code == 200
        audit_before = len(store.audit_records)
        store.available = False
        response = client.post(
            "/api/v1/auth/revoke-all",
            json={},
            headers={"Origin": "https://evil.test"},
        )
        assert response.status_code == 403
        assert len(store.audit_records) == audit_before

    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.fields["domain"] == "auth"
    assert event.fields["action"] == "request_boundary"
    assert event.fields["denied"] is True
    assert event.fields["stage"] == "transaction"
    assert event.reason == "audit_write_failed"
    assert event.trace is not None
    assert event.trace.get("trace_id") == trace_id
    assert capture.find(event="audit.auth.request_boundary") == []


def test_auth_flow_bridges_committed_records_to_audit_events() -> None:
    capture = _configure_capture()
    app, store, token = fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        assert (
            client.post(
                "/api/v1/auth/recovery-codes",
                json={},
                headers={"Origin": ORIGIN},
            ).status_code
            == 403
        )
        assert post(client, "revoke-all").status_code == 200

    complete_events = capture.find(event="audit.auth.complete")
    assert len(complete_events) == 1
    complete_event = complete_events[0]
    assert complete_event.outcome == "ok"
    assert complete_event.fields["bridge_depth"] == 1
    assert complete_event.fields["source"] == AUDIT_BRIDGE_SOURCE
    assert complete_event.fields["actor_scope"] == f"owner:{store.owner_id}"
    assert complete_event.fields["policy_version"] == AUTH_POLICY_VERSION
    assert complete_event.trace is not None
    assert complete_event.trace.get("trace_id")

    denied_events = capture.find(event="audit.auth.recovery-codes")
    assert len(denied_events) == 1
    denied_event = denied_events[0]
    assert denied_event.outcome == "denied"
    assert denied_event.fields["bridge_depth"] == 1
    assert should_ignore_for_audit_write(denied_event) is True

    # Bridged events never create new auth audit rows.
    assert all(
        row.event in {
            "setup-options",
            "complete",
            "revoke-all",
            "recovery-codes",
        }
        for row in store.audit_records
    )
    auth_bridge = app.state.auth.audit_bridge.logging_bridge
    assert auth_bridge.emitted_count >= 4
    assert auth_bridge.loop_blocked_count == 0
    assert auth_bridge.failure_count == 0


def test_config_audit_bridge_commits_and_bridges_once_without_recursion() -> None:
    capture = _configure_capture()
    bridge = ConfigAuditBridge()
    record_id = "config-evt-once"

    first = bridge.record_change(
        action="setup_complete",
        actor_scope="owner:11111111-1111-1111-1111-111111111111",
        object_ref="config:install",
        changed_fields=["server.timezone", "providers[0].endpoint"],
        previous_version="1",
        new_version="1",
        outcome="ok",
        trace_id="trace-config-bridge",
        request_id="req-config-bridge",
        event_id=record_id,
    )
    second = bridge.record_change(
        action="setup_complete",
        actor_scope="owner:11111111-1111-1111-1111-111111111111",
        object_ref="config:install",
        changed_fields=["server.timezone", "providers[0].endpoint"],
        previous_version="1",
        new_version="1",
        outcome="ok",
        trace_id="trace-config-bridge",
        request_id="req-config-bridge",
        event_id=record_id,
    )

    assert first.committed is True
    assert second.committed is True
    assert first.record.event_id == record_id
    assert first.record.metadata == {
        "changed_fields": ["server.timezone", "providers[0].endpoint"],
        "previous_version": "1",
        "new_version": "1",
    }
    assert first.record.outcome == "ok"

    events = capture.find(event="audit.config.setup_complete")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "ok"
    assert event.fields["bridge_depth"] == 1
    assert event.fields["source"] == AUDIT_BRIDGE_SOURCE
    assert event.fields["audit_bridge"] is True
    assert event.fields["actor_scope"] == first.record.actor_scope
    assert event.fields["object_ref"] == "config:install"
    assert event.fields["policy_version"] == "1"
    assert event.fields["audit_record_id"] == record_id
    assert event.trace == {
        "trace_id": "trace-config-bridge",
        "request_id": "req-config-bridge",
    }

    assert should_ignore_for_audit_write(event) is True
    store = bridge.audit_store
    assert isinstance(store, InMemoryAuditStore)
    records = store.records
    assert len(records) == 1
    assert records[0].event_id == record_id
    assert bridge.logging_bridge.emitted_count == 1
    assert bridge.logging_bridge.loop_blocked_count == 0
    assert bridge.logging_bridge.failure_count == 0
    assert bridge.write_failure_count == 0


def test_config_audit_write_failure_emits_safe_event_and_never_leaks_secrets() -> None:
    capture = _configure_capture()
    store = _FailingAuditStore()
    bridge = ConfigAuditBridge(store)

    result = bridge.record_change(
        action="setup_complete",
        actor_scope="owner:11111111-1111-1111-1111-111111111111",
        object_ref="config:install",
        changed_fields=["server.postgres_password", "providers[0].api_key"],
        previous_version=None,
        new_version="1",
        outcome="failed",
        reason="io_error",
    )

    assert result.committed is False
    assert store.calls == 1
    assert bridge.write_failure_count == 1
    assert capture.find(event="audit.config.setup_complete") == []

    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "failed"
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "config"
    assert event.fields["action"] == "setup_complete"
    _assert_no_secret_values(event.to_json())
    _assert_no_secret_values(json.dumps(result.record.metadata))


class _AppendFailingTx:
    async def append_audit(self, audit: AuthAuditRecord) -> None:
        del audit
        raise AuthUnavailable


def test_auth_audit_append_failure_emits_stage_trace_and_keeps_denial() -> None:
    capture = _configure_capture()
    app, _store, _token = fixture()
    service = app.state.auth
    audit_trace_id = uuid4()
    request = SimpleNamespace(
        state=SimpleNamespace(request_id="req-auth-stage", trace_id=audit_trace_id)
    )
    audit = AuthAuditRecord(
        event="session_access",
        outcome="denied",
        trace_id=audit_trace_id,
        occurred_at=datetime(2026, 12, 31, 12, 0, tzinfo=UTC),
        target_id="auth:request",
        status_code=401,
        error_code="session_missing",
    )

    async def run():
        with isolated_trace_context(
            make_trace(
                trace_id="trace-auth-stage",
                request_id="req-auth-stage",
            )
        ):
            return await service._record_auth_audit(
                _AppendFailingTx(),
                audit,
                request,
                denied=True,
            )

    result = asyncio.run(run())
    assert result.committed is False
    assert result.record.outcome == "denied"
    assert capture.find(event="audit.auth.session_access") == []

    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "failed"
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "auth"
    assert event.fields["action"] == "session_access"
    assert event.fields["denied"] is True
    assert event.fields["stage"] == "append_audit"
    assert event.trace is not None
    assert event.trace.get("trace_id") == "trace-auth-stage"
    assert event.trace.get("request_id") == "req-auth-stage"
    _assert_no_secret_values(event.to_json())


def _cipher() -> ChatCipher:
    return ChatCipher({1: secrets.token_bytes(32)}, active_version=1)


def _offline_server(*, timezone: str = "Asia/Seoul") -> ServerEnvConfig:
    return ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_port": 5432,
            "postgres_database": "pda",
            "postgres_username": "owner",
            "postgres_password": POSTGRES_SECRET,
            "origin": ORIGIN,
            "timezone": timezone,
        }
    )


def _setup_app(
    tmp_path: Path,
    audit_bridge: ConfigAuditBridge,
) -> tuple[TestClient, UUID, Path]:
    app = create_app(origin=ORIGIN)
    owner_id = uuid4()
    server = _offline_server()
    config_path = tmp_path / "deploy" / "config.yaml"
    provider_store = InMemoryProviderStore(_cipher())
    created = asyncio.run(
        provider_store.create_provider(
            owner_id,
            ProviderCreateRecord(
                provider_key="primary",
                adapter_type="openai_compatible",
                endpoint="https://compat.example.test/v1",
                capabilities=["llm"],
                capability_models={"llm": "compat-model"},
                api_key=PROVIDER_SECRET,
                key_scope_hash=None,
                timeout_seconds=60.0,
                is_default=True,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(),
            ),
        )
    )
    asyncio.run(
        provider_store.update_capability(
            owner_id,
            created.id,
            ProviderCapabilityView(last_test_status="ok"),
        )
    )
    app.state.providers_store = provider_store

    async def authorize(_request: Any) -> UUID:
        return owner_id

    install_setup(
        app,
        settings=SetupSettings(config_path=config_path, server=server),
        authorize=authorize,
        state=InMemorySetupStateStore(),
        audit_bridge=audit_bridge,
    )
    return TestClient(app, base_url=ORIGIN), owner_id, config_path


def test_setup_complete_config_audit_records_field_names_versions_and_no_secrets(
    tmp_path: Path,
) -> None:
    capture = _configure_capture()
    bridge = ConfigAuditBridge()
    client, owner_id, config_path = _setup_app(tmp_path, bridge)
    previous = _offline_server(timezone="Europe/Berlin")
    write_install_config(
        config_path,
        InstallConfig(schema_version=1, server=previous, providers=()),
    )

    with client:
        response = client.post(
            "/api/v1/setup/complete",
            headers={"Origin": ORIGIN},
        )

    assert response.status_code == 200, response.text
    assert config_path.exists()

    assert isinstance(bridge.audit_store, InMemoryAuditStore)
    records = bridge.audit_store.records
    assert len(records) == 1
    record = records[0]
    assert record.domain == "config"
    assert record.action == "setup_complete"
    assert record.actor_scope == f"owner:{owner_id}"
    assert record.object_ref == "config:install"
    assert record.outcome == "ok"
    assert record.policy_version == "1"
    assert record.trace_id
    assert record.event_id.startswith("config-")
    assert record.metadata["previous_version"] == "1"
    assert record.metadata["new_version"] == "1"
    changed = record.metadata["changed_fields"]
    assert isinstance(changed, list)
    assert "server.timezone" in changed
    assert "providers" in changed

    events = capture.find(event="audit.config.setup_complete")
    assert len(events) == 1
    event = events[0]
    assert event.outcome == "ok"
    assert event.fields["bridge_depth"] == 1
    assert event.fields["source"] == AUDIT_BRIDGE_SOURCE
    assert event.fields["actor_scope"] == f"owner:{owner_id}"
    assert event.fields["object_ref"] == "config:install"
    assert event.fields["policy_version"] == "1"
    assert should_ignore_for_audit_write(event) is True

    _assert_no_secret_values(json.dumps(record.metadata))
    _assert_no_secret_values(event.to_json())
    _assert_no_secret_values(json.dumps([r.metadata for r in records]))
    assert bridge.logging_bridge.loop_blocked_count == 0
    assert bridge.write_failure_count == 0


def test_retention_policy_change_audits_field_names_versions_and_trace() -> None:
    capture = _configure_capture()
    bridge = ConfigAuditBridge()
    owner_id = uuid4()
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    service = RetentionService(InMemoryRetentionStore(), audit_bridge=bridge)

    async def run() -> None:
        with isolated_trace_context(
            make_trace(
                trace_id="trace-retention-1",
                request_id="req-retention-1",
            )
        ):
            updated = await service.update_policy(
                owner_id,
                retention_days=14,
                archive_days=30,
                expected_version=0,
                now=now,
            )
            assert updated.version == 1
            assert updated.retention_days == 14
            second = await service.update_policy(
                owner_id,
                retention_days=21,
                archive_days=30,
                expected_version=1,
                now=now,
            )
            assert second.version == 2

    asyncio.run(run())

    assert isinstance(bridge.audit_store, InMemoryAuditStore)
    records = bridge.audit_store.records
    assert len(records) == 2
    first, second = records
    assert first.domain == "config"
    assert first.action == "retention_update"
    assert first.actor_scope == f"owner:{owner_id}"
    assert first.object_ref == "config:retention"
    assert first.outcome == "ok"
    assert first.trace_id == "trace-retention-1"
    assert first.request_id == "req-retention-1"
    assert first.policy_version == "1"
    assert first.metadata == {
        "changed_fields": ["archive_days", "retention_days"],
        "previous_version": "0",
        "new_version": "1",
    }
    assert second.metadata == {
        "changed_fields": ["retention_days"],
        "previous_version": "1",
        "new_version": "2",
    }
    serialized = json.dumps([first.metadata, second.metadata])
    for value in ("14", "21", "30"):
        assert value not in serialized

    events = capture.find(event="audit.config.retention_update")
    assert len(events) == 2
    assert all(event.outcome == "ok" for event in events)
    assert events[0].trace == {
        "trace_id": "trace-retention-1",
        "request_id": "req-retention-1",
    }
    assert [event.fields["changed_fields"] for event in events] == [
        ["archive_days", "retention_days"],
        ["retention_days"],
    ]
    assert [event.fields["previous_version"] for event in events] == ["0", "1"]
    assert [event.fields["policy_version"] for event in events] == ["1", "2"]
    for event in events:
        assert "retention_days" not in event.fields
        assert "archive_days" not in event.fields
    assert all(should_ignore_for_audit_write(event) is True for event in events)
    _assert_no_secret_values(json.dumps([first.metadata, second.metadata]))
    _assert_no_secret_values(json.dumps([event.to_dict() for event in events]))


def test_retention_version_conflict_audits_denied_not_ok() -> None:
    capture = _configure_capture()
    bridge = ConfigAuditBridge()
    owner_id = uuid4()
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    service = RetentionService(InMemoryRetentionStore(), audit_bridge=bridge)

    async def run() -> None:
        with (
            isolated_trace_context(make_trace(trace_id="trace-retention-conflict")),
            pytest.raises(RetentionConflict),
        ):
            await service.update_policy(
                owner_id,
                retention_days=14,
                archive_days=None,
                expected_version=5,
                now=now,
            )

    asyncio.run(run())

    assert isinstance(bridge.audit_store, InMemoryAuditStore)
    records = bridge.audit_store.records
    assert len(records) == 1
    record = records[0]
    assert record.domain == "config"
    assert record.action == "retention_update"
    assert record.outcome == "denied"
    assert record.reason == "retention_version_conflict"
    assert record.trace_id == "trace-retention-conflict"
    assert record.metadata == {
        "changed_fields": ["retention_days"],
        "previous_version": "0",
        "new_version": None,
    }
    assert all(item.outcome != "ok" for item in records)
    events = capture.find(event="audit.config.retention_update")
    assert len(events) == 1
    event = events[0]
    assert event.outcome == "denied"
    assert event.fields["changed_fields"] == ["retention_days"]
    assert event.fields["previous_version"] == "0"


def test_retention_update_durable_event_keeps_change_metadata_after_restart() -> None:
    capture = _configure_capture()
    owner_id = uuid4()
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)

    async def run_first_process() -> None:
        bridge = ConfigAuditBridge()
        service = RetentionService(InMemoryRetentionStore(), audit_bridge=bridge)
        with isolated_trace_context(make_trace(trace_id="trace-retention-durable")):
            updated = await service.update_policy(
                owner_id,
                retention_days=14,
                archive_days=30,
                expected_version=0,
                now=now,
            )
            assert updated.version == 1
            assert isinstance(bridge.audit_store, InMemoryAuditStore)

    asyncio.run(run_first_process())

    # The process-local InMemoryAuditStore is gone on restart; the bridged
    # operational event is the durable record of what changed.
    events = capture.find(event="audit.config.retention_update")
    assert len(events) == 1
    event = events[0]
    assert event.fields["changed_fields"] == ["archive_days", "retention_days"]
    assert event.fields["previous_version"] == "0"
    assert event.fields["policy_version"] == "1"
    assert set(event.fields) >= {
        "bridge_depth",
        "source",
        "audit_bridge",
        "audit_record_id",
        "actor_scope",
        "object_ref",
        "policy_version",
        "changed_fields",
        "previous_version",
    }
    assert "retention_days" not in event.fields
    assert "archive_days" not in event.fields
    _assert_no_secret_values(event.to_json())


class _RaisingRetentionStore(InMemoryRetentionStore):
    def __init__(self, exc: Exception) -> None:
        super().__init__()
        self._exc = exc

    async def set(
        self,
        owner_id: UUID,
        *,
        retention_days: int,
        archive_days: int | None,
        expected_version: int,
        now: datetime,
    ) -> RetentionPolicy:
        del owner_id, retention_days, archive_days, expected_version, now
        raise self._exc


def test_retention_conflict_and_failure_reasons_are_normalized_codes() -> None:
    capture = _configure_capture()
    owner_id = uuid4()
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    conflict_bridge = ConfigAuditBridge()
    conflict_service = RetentionService(
        _RaisingRetentionStore(
            RetentionConflict(
                "synthetic conflict secret=sk-test-secret-1234567890 "
                "/home/alice/private"
            )
        ),
        audit_bridge=conflict_bridge,
    )

    async def run_conflict() -> None:
        with pytest.raises(RetentionConflict):
            await conflict_service.update_policy(
                owner_id,
                retention_days=14,
                archive_days=None,
                expected_version=0,
                now=now,
            )

    asyncio.run(run_conflict())
    assert isinstance(conflict_bridge.audit_store, InMemoryAuditStore)
    conflict_record = conflict_bridge.audit_store.records[0]
    assert conflict_record.outcome == "denied"
    assert conflict_record.reason == "retention_version_conflict"
    _assert_no_secret_values(json.dumps(conflict_record.metadata))
    conflict_events = capture.find(event="audit.config.retention_update")
    assert len(conflict_events) == 1
    assert conflict_events[0].fields["changed_fields"] == ["retention_days"]
    assert conflict_events[0].fields["previous_version"] == "0"
    _assert_no_secret_values(conflict_events[0].to_json())

    failure_bridge = ConfigAuditBridge()
    failure_service = RetentionService(
        _RaisingRetentionStore(
            RuntimeError(
                "synthetic failure secret=sk-test-secret-1234567890 /home/alice/private"
            )
        ),
        audit_bridge=failure_bridge,
    )

    async def run_failure() -> None:
        with pytest.raises(RuntimeError):
            await failure_service.update_policy(
                owner_id,
                retention_days=14,
                archive_days=None,
                expected_version=0,
                now=now,
            )

    asyncio.run(run_failure())
    assert isinstance(failure_bridge.audit_store, InMemoryAuditStore)
    failure_record = failure_bridge.audit_store.records[0]
    assert failure_record.outcome == "failed"
    assert failure_record.reason == "retention_update_failed"
    _assert_no_secret_values(json.dumps(failure_record.metadata))
    failure_events = capture.find(event="audit.config.retention_update")
    assert len(failure_events) == 2
    assert failure_events[1].outcome == "failed"
    _assert_no_secret_values(failure_events[1].to_json())


def test_retention_audit_write_failure_is_observed_and_policy_still_commits() -> None:
    capture = _configure_capture()
    failing_store = _FailingAuditStore()
    bridge = ConfigAuditBridge(failing_store)
    retention_store = InMemoryRetentionStore()
    owner_id = uuid4()
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    service = RetentionService(retention_store, audit_bridge=bridge)

    async def run() -> None:
        with isolated_trace_context(make_trace(trace_id="trace-retention-failed")):
            updated = await service.update_policy(
                owner_id,
                retention_days=14,
                archive_days=None,
                expected_version=0,
                now=now,
            )
            assert updated.version == 1
            assert (await retention_store.get(owner_id)).retention_days == 14

    asyncio.run(run())

    assert failing_store.calls == 1
    assert bridge.write_failure_count == 1
    assert capture.find(event="audit.config.retention_update") == []
    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.fields["domain"] == "config"
    assert event.fields["action"] == "retention_update"
    assert event.reason == "audit_write_failed"
    assert event.trace is not None
    assert event.trace.get("trace_id") == "trace-retention-failed"
    _assert_no_secret_values(event.to_json())


def test_notification_channel_and_routing_audit_include_safe_metadata(
    postgres_dsn: str,
) -> None:
    from sqlalchemy import select

    from pda_notifications.channels.config import (
        NotificationRouting,
        WebhookChannelConfig,
    )
    from pda_persistence.alembic_runner import apply_migrations
    from pda_persistence.db import create_engine, create_sessionmaker
    from pda_persistence.notifications import PostgresNotificationStore
    from pda_persistence.schema import notification_audit
    from pda_persistence.settings import ChatCipher

    async def exercise() -> None:
        await apply_migrations(postgres_dsn, Path("migrations"))
        owner_id = uuid4()
        now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
        engine = create_engine(
            postgres_dsn,
            pool_size=2,
            pool_timeout=3.0,
            command_timeout=10.0,
        )
        try:
            sessions = create_sessionmaker(engine)
            store = PostgresNotificationStore(
                sessions, ChatCipher({1: bytes(range(32))}, 1)
            )
            await store.set_owner(owner_id, now)
            await store.save_channel(
                owner_id,
                "webhook",
                WebhookChannelConfig(
                    enabled=True,
                    url="https://hooks.example.test/notify",
                    auth_type="bearer",
                ),
                now,
                secret="webhook-audit-secret",
                actor_scope=f"owner:{owner_id}",
                trace_id="trace-notif-1",
            )
            await store.save_channel(
                owner_id,
                "webhook",
                WebhookChannelConfig(
                    enabled=False,
                    url="https://hooks.example.test/notify",
                    auth_type="bearer",
                ),
                now + timedelta(seconds=1),
                expected_version=1,
                clear_secret=True,
                actor_scope=f"owner:{owner_id}",
                trace_id="trace-notif-2",
            )
            await store.set_routing_with_version(
                owner_id,
                NotificationRouting(direct={"HIGH": ("webhook",)}, fallback={}),
                expected_version=0,
                now=now + timedelta(seconds=2),
                actor_scope=f"owner:{owner_id}",
                trace_id="trace-notif-3",
            )
            async with sessions() as session:
                rows = (
                    (
                        await session.execute(
                            select(
                                notification_audit.c.action,
                                notification_audit.c.record,
                            )
                            .where(notification_audit.c.owner_id == owner_id)
                            .order_by(
                                notification_audit.c.occurred_at,
                                notification_audit.c.event_id,
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
        finally:
            await engine.dispose()

        assert [row["action"] for row in rows] == [
            "channel.updated",
            "channel.updated",
            "routing.updated",
        ]
        first, second, third = (row["record"] for row in rows)
        assert first["previous_version"] == 0
        assert first["version"] == 1
        assert first["outcome"] == "ok"
        assert first["actor_scope"] == f"owner:{owner_id}"
        assert first["trace_id"] == "trace-notif-1"
        assert {"enabled", "url", "secret"} <= set(first["changed_fields"])

        assert second["previous_version"] == 1
        assert second["version"] == 2
        assert second["outcome"] == "ok"
        assert second["trace_id"] == "trace-notif-2"
        assert {"enabled", "secret"} <= set(second["changed_fields"])

        assert third["previous_version"] == 0
        assert third["version"] == 1
        assert third["outcome"] == "ok"
        assert third["actor_scope"] == f"owner:{owner_id}"
        assert third["trace_id"] == "trace-notif-3"
        assert "direct" in third["changed_fields"]

        serialized = json.dumps([dict(row) for row in rows], default=str)
        assert "webhook-audit-secret" not in serialized
        assert "hooks.example.test" not in serialized

    asyncio.run(exercise())


def test_audit_tables_revoke_update_delete_truncate_from_public(
    postgres_dsn: str,
) -> None:
    from sqlalchemy import text

    from pda_persistence.alembic_runner import apply_migrations
    from pda_persistence.db import create_engine

    audit_tables = (
        "auth_audit",
        "provider_audit",
        "tool_audit",
        "notification_audit",
    )

    async def exercise() -> None:
        await apply_migrations(postgres_dsn, Path("migrations"))
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                for table in audit_tables:
                    privileges = (
                        await connection.execute(
                            text(
                                "SELECT "
                                f"has_table_privilege('public', '{table}', "
                                "'UPDATE') AS can_update, "
                                f"has_table_privilege('public', '{table}', "
                                "'DELETE') AS can_delete, "
                                f"has_table_privilege('public', '{table}', "
                                "'TRUNCATE') AS can_truncate"
                            )
                        )
                    ).one()
                    assert privileges.can_update is False, table
                    assert privileges.can_delete is False, table
                    assert privileges.can_truncate is False, table
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_setup_complete_keeps_side_effect_once_when_config_audit_write_fails(
    tmp_path: Path,
) -> None:
    capture = _configure_capture()
    failing_store = _FailingAuditStore()
    bridge = ConfigAuditBridge(failing_store)
    client, _owner_id, config_path = _setup_app(tmp_path, bridge)

    with client:
        response = client.post(
            "/api/v1/setup/complete",
            headers={"Origin": ORIGIN},
        )

    # Audit storage failure must not break the completed setup or re-run it.
    assert response.status_code == 200, response.text
    assert config_path.exists()
    assert failing_store.calls == 1
    assert bridge.write_failure_count == 1
    assert capture.find(event="audit.config.setup_complete") == []

    events = capture.find(event="audit.write_failed")
    assert len(events) == 1
    event = events[0]
    assert event.component == "audit"
    assert event.outcome == "failed"
    assert event.reason == "audit_write_failed"
    assert event.fields["domain"] == "config"
    assert event.fields["action"] == "setup_complete"
    assert "denied" not in event.fields
    _assert_no_secret_values(event.to_json())
    assert bridge.logging_bridge.emitted_count == 0
    assert bridge.logging_bridge.loop_blocked_count == 0
