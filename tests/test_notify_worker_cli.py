"""Independent notification worker CLI isolation, parsing, and execution."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import insert, select

from pda_logging import shutdown_logging
from pda_notifications.channels.base import NotificationProvider
from pda_notifications.channels.config import (
    ChannelKind,
    DeliveryTaskSpec,
    NotificationRouting,
    NotificationsConfig,
    WebhookChannelConfig,
    WebhookSeedConfig,
)
from pda_notifications.channels.testing import MockNotificationProvider
from pda_notifications.delivery import NotificationDeliveryOrchestrator
from pda_notifications.model import NotificationCreate
from pda_notifications.policy import NotificationPolicy, QuietHours
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_notifications.worker import NotifyWorker, TickResult
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig, write_install_config
from pda_persistence.notifications import PostgresNotificationPolicyStore
from pda_persistence.schema import (
    notification_channel,
    owner,
    settings,
    worker_heartbeat,
)
from pda_persistence.server_timezone import PostgresServerTimezoneStore
from pda_worker import notify

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    yield
    shutdown_logging(timeout=2.0)


def _install_config() -> InstallConfig:
    return InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": "db.example.test",
                "postgres_database": "pda",
                "postgres_username": "owner",
                "postgres_password": "db-secret",
                "origin": "https://companion.example.test",
                "timezone": "Asia/Seoul",
            }
        ),
    )


def test_loading_notify_module_does_not_import_agent_runtime_or_tools() -> None:
    script = """
import sys
import pda_worker.notify

forbidden = {
    "pda_agent_runtime",
    "pda_mcp",
    "pda_providers",
    "pda_security",
    "pda_worker.chat",
    "pda_worker.chat_tools",
    "pda_worker.reconciler",
    "pda_worker.runtime",
    "pda_worker.sources",
    "pda_worker.specialist",
}
loaded = sorted(
    name
    for name in sys.modules
    if name in forbidden
    or any(
        name.startswith(prefix + ".")
        for prefix in (
            "pda_agent_runtime",
            "pda_mcp",
            "pda_providers",
            "pda_security",
            "pda_worker.chat",
            "pda_worker.chat_tools",
            "pda_worker.reconciler",
            "pda_worker.runtime",
            "pda_worker.sources",
            "pda_worker.specialist",
        )
    )
)
if loaded:
    print(",".join(loaded))
    raise SystemExit(1)
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_package_lazy_exports_keep_metadata_without_importing_runtime() -> None:
    import pda_worker

    assert "DynamicAgentWorker" in pda_worker.__all__
    assert "LLMBundle" in pda_worker.__all__
    assert "SlotReconciler" in pda_worker.__all__
    assert "SpecialistWorker" in pda_worker.__all__
    assert "build_llm_bundle_from_provider_store" in pda_worker.__all__
    with pytest.raises(AttributeError):
        pda_worker.__getattr__("does_not_exist")


def test_cli_parser_accepts_config_poll_interval_and_once(tmp_path: Path) -> None:
    parser = notify._parser()
    config_path = tmp_path / "config.yaml"
    args = parser.parse_args(
        [
            "--config",
            str(config_path),
            "--poll-interval",
            "0.25",
            "--once",
        ]
    )
    assert args.config == config_path
    assert args.poll_interval == 0.25
    assert args.once is True

    defaults = parser.parse_args([])
    assert defaults.config is None
    assert defaults.poll_interval == 1.0
    assert defaults.once is False


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "not-a-number"])
def test_cli_parser_rejects_invalid_poll_interval(value: str) -> None:
    parser = notify._parser()
    with pytest.raises(SystemExit) as error:
        parser.parse_args(["--poll-interval", value])
    assert error.value.code == 2


def test_main_returns_2_for_missing_config_without_logging_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing-secret-name.yaml"
    code = notify.main(["--config", str(missing)])
    assert code == 2
    err = capsys.readouterr().err
    assert "notify_worker_config_error code=config_missing" in err
    assert str(missing) not in err


def test_main_returns_2_for_invalid_config_without_logging_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "sk-config-secret-must-not-leak"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "server:",
                "  postgres_host: db.example.test",
                "  postgres_database: pda",
                "  postgres_username: owner",
                "  origin: not-an-origin",
                "providers:",
                "  - provider_key: primary",
                "    endpoint: https://llm.example.test/v1",
                f"    api_key: {secret}",
            ]
        ),
        encoding="utf-8",
    )
    code = notify.main(["--config", str(config_path)])
    assert code == 2
    err = capsys.readouterr().err
    assert "notify_worker_config_error code=invalid_config" in err
    assert secret not in err
    assert str(config_path) not in err


def test_main_once_runs_tick_and_records_heartbeat_then_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    write_install_config(config_path, _install_config())

    store = InMemoryNotificationStore()
    service = NotificationService(store)
    orchestrator = NotificationDeliveryOrchestrator(store, service=service)
    worker = NotifyWorker(
        store,
        orchestrator=orchestrator,
        service=service,
        worker_id="notify-test",
    )
    tick_calls: list[bool] = []
    closed: list[bool] = []
    reloaded: list[bool] = []

    async def fake_tick(self: NotifyWorker, limit: int | None = None) -> TickResult:
        del self, limit
        tick_calls.append(True)
        return TickResult()

    async def fake_reload_policy() -> None:
        reloaded.append(True)

    async def fake_close() -> None:
        closed.append(True)

    runtime = notify.NotifyRuntime(
        worker=worker,
        store=store,
        close=fake_close,
        reload_policy=fake_reload_policy,
    )

    async def fake_build_runtime(
        _install: InstallConfig, *, config_path: Path | None = None
    ) -> notify.NotifyRuntime:
        del config_path
        return runtime

    monkeypatch.setattr(NotifyWorker, "tick", fake_tick)
    monkeypatch.setattr(notify, "build_runtime", fake_build_runtime)

    code = notify.main(["--config", str(config_path), "--once"])

    assert code == 0
    assert tick_calls == [True]
    assert reloaded == [True]
    assert closed == [True]
    heartbeat = asyncio.run(store.get_heartbeat("notify-test"))
    assert heartbeat is not None
    observed_at, status = heartbeat
    assert isinstance(observed_at, datetime)
    assert observed_at.tzinfo is UTC
    assert status == "ready"


def test_main_once_with_postgres_seeds_config_and_records_notify_heartbeat(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def prepare_owner() -> UUID:
        await apply_migrations(postgres_dsn, ROOT / "migrations")
        engine = create_engine(
            postgres_dsn,
            pool_size=1,
            pool_timeout=3.0,
            command_timeout=3.0,
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
            return owner_id
        finally:
            await engine.dispose()

    owner_id = asyncio.run(prepare_owner())
    parts = urlsplit(postgres_dsn)
    sslmode = parse_qs(parts.query).get("sslmode", [None])[0]
    config = InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": parts.hostname,
                "postgres_port": parts.port or 5432,
                "postgres_database": parts.path.lstrip("/") or "postgres",
                "postgres_username": parts.username or "postgres",
                "postgres_password": parts.password,
                "postgres_sslmode": sslmode,
                "chat_keys_ref": tmp_path / "chat-keys.json",
                "active_key_version": 1,
                "vapid_keys_ref": tmp_path / "vapid-keys.json",
                "notifications": NotificationsConfig(
                    webhook=WebhookSeedConfig(
                        enabled=True,
                        url="https://hooks.example.test/notify",
                    ),
                    routing=NotificationRouting(
                        direct={"HIGH": ("webhook",)},
                        fallback={"HIGH": ()},
                    ),
                ),
            }
        ),
    )
    config_path = tmp_path / "config.yaml"
    write_install_config(config_path, config)

    code = notify.main(["--config", str(config_path), "--once"])
    assert code == 0

    async def verify() -> tuple[list[str], dict[str, str] | None, object]:
        engine = create_engine(
            postgres_dsn,
            pool_size=1,
            pool_timeout=3.0,
            command_timeout=3.0,
        )
        sessions = create_sessionmaker(engine)
        try:
            async with sessions() as session:
                kinds = (
                    (
                        await session.execute(
                            select(notification_channel.c.kind).where(
                                notification_channel.c.owner_id == owner_id
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                heartbeat = (
                    (
                        await session.execute(
                            select(
                                worker_heartbeat.c.role,
                                worker_heartbeat.c.status,
                            ).where(worker_heartbeat.c.role == "notify")
                        )
                    )
                    .mappings()
                    .first()
                )
                routing = await session.scalar(
                    select(settings.c.value).where(
                        settings.c.scope == "notification",
                        settings.c.key == "channel_routing",
                    )
                )
            return list(kinds), dict(heartbeat) if heartbeat else None, routing
        finally:
            await engine.dispose()

    kinds, heartbeat, routing = asyncio.run(verify())
    assert kinds == ["webhook"]
    assert heartbeat == {"role": "notify", "status": "ready"}
    assert routing is not None


def test_notify_worker_reload_policy_revalidates_delayed_task(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def prepare_owner() -> UUID:
        await apply_migrations(postgres_dsn, ROOT / "migrations")
        engine = create_engine(
            postgres_dsn,
            pool_size=1,
            pool_timeout=3.0,
            command_timeout=3.0,
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
            return owner_id
        finally:
            await engine.dispose()

    owner_id = asyncio.run(prepare_owner())
    parts = urlsplit(postgres_dsn)
    sslmode = parse_qs(parts.query).get("sslmode", [None])[0]
    config = InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": parts.hostname,
                "postgres_port": parts.port or 5432,
                "postgres_database": parts.path.lstrip("/") or "postgres",
                "postgres_username": parts.username or "postgres",
                "postgres_password": parts.password,
                "postgres_sslmode": sslmode,
                "timezone": "America/New_York",
                "chat_keys_ref": tmp_path / "chat-keys.json",
                "active_key_version": 1,
                "vapid_keys_ref": tmp_path / "vapid-keys.json",
            }
        ),
    )
    config_path = tmp_path / "config.yaml"
    write_install_config(config_path, config)
    due = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)  # 09:30 EST / 23:30 KST
    quiet_end = datetime(2026, 12, 23, 22, 0, tzinfo=UTC)  # 07:00 KST
    provider = MockNotificationProvider("webhook")

    async def scenario() -> None:
        runtime = await notify.build_runtime(config, config_path=config_path)
        try:
            engine = create_engine(
                postgres_dsn,
                pool_size=1,
                pool_timeout=3.0,
                command_timeout=3.0,
            )
            sessions = create_sessionmaker(engine)
            try:
                policy_store = PostgresNotificationPolicyStore(sessions)
                await policy_store.set(
                    owner_id,
                    NotificationPolicy(
                        quiet_hours=QuietHours(
                            enabled=True, start=time(22, 0), end=time(7, 0)
                        )
                    ),
                    expected_version=0,
                    now=due,
                )
                assert runtime.reload_policy is not None
                await runtime.reload_policy()

                channel = await runtime.store.save_channel(
                    owner_id,
                    "webhook",
                    WebhookChannelConfig(
                        enabled=True, url="https://hooks.example.test/notify"
                    ),
                    due,
                )
                await runtime.store.set_routing(
                    owner_id,
                    NotificationRouting(
                        direct={"NORMAL": ("webhook",)},
                        fallback={},
                        max_attempts=1,
                        expires_after_seconds=60,
                    ),
                    due,
                )
                runtime.worker.orchestrator._providers = cast(
                    dict[ChannelKind, NotificationProvider],
                    {"webhook": provider},
                )
                clock = [due]
                runtime.worker._now = lambda: clock[0]

                async def enqueue_task(key: str) -> tuple[UUID, UUID]:
                    notification, _ = await runtime.store.create(
                        owner_id,
                        NotificationCreate(
                            severity="NORMAL",
                            type="incident.opened",
                            source_ref=f"incident:{key}",
                            summary="서버 상태 이상",
                            dedup_key=key,
                            deep_link="/app/inbox",
                        ),
                        due,
                    )
                    task, _ = await runtime.store.enqueue_task(
                        DeliveryTaskSpec(
                            notification_id=notification.id,
                            owner_id=owner_id,
                            channel="webhook",
                            destination_ref=f"webhook:{channel.id}",
                            max_attempts=1,
                            next_attempt_at=due,
                            expires_at=due + timedelta(seconds=60),
                        ),
                        due,
                    )
                    return notification.id, task.id

                # Timezone change before the due time: 14:30 UTC is 09:30 EST
                # (outside quiet hours) but 23:30 KST (inside quiet hours).
                timezone_task_notification, timezone_task = await enqueue_task(
                    "incident:timezone"
                )
                timezone_store = PostgresServerTimezoneStore(sessions)
                record = await timezone_store.get()
                assert record is not None
                await timezone_store.update_with_yaml(
                    "Asia/Seoul",
                    expected_version=record.version,
                    config_path=config_path,
                )
                await runtime.reload_policy()

                deferred = await runtime.worker.tick()
                assert deferred.claimed == 1
                assert deferred.deferred == 1
                assert deferred.sent == 0
                assert deferred.failed == 0
                assert provider.events == []
                stored = await runtime.store.get_task(timezone_task)
                assert stored.state == "pending"
                assert stored.next_attempt_at == quiet_end
                assert stored.expires_at == quiet_end + timedelta(seconds=60)
                assert stored.attempt_count == 0
                assert stored.last_error_code == "quiet_hours_deferred"

                # Policy change before the next due time: disabling quiet hours
                # makes both the due task and the previously deferred task
                # deliver immediately without waiting for the old wake time.
                await policy_store.set(
                    owner_id,
                    NotificationPolicy(),
                    expected_version=1,
                    now=due,
                )
                await runtime.reload_policy()
                policy_notification, policy_task = await enqueue_task("incident:policy")
                delivered = await runtime.worker.tick()
                assert delivered.claimed == 2
                assert delivered.sent == 2
                assert delivered.deferred == 0
                assert len(provider.events) == 2
                stored_policy_task = await runtime.store.get_task(policy_task)
                assert stored_policy_task.state == "sent"
                assert (
                    await runtime.store.get(owner_id, policy_notification)
                ).delivered_at is not None
                stored_timezone_task = await runtime.store.get_task(timezone_task)
                assert stored_timezone_task.state == "sent"
                assert (
                    await runtime.store.get(owner_id, timezone_task_notification)
                ).delivered_at is not None

                # Advancing to the old quiet end must not duplicate delivery.
                clock[0] = quiet_end
                resumed = await runtime.worker.tick()
                assert resumed.claimed == 0
                assert resumed.sent == 0
                assert len(provider.events) == 2
            finally:
                await engine.dispose()
        finally:
            await runtime.close()

    asyncio.run(scenario())


def test_notify_worker_runtime_resolves_service_timezone_and_refreshes_without_restart(
    postgres_dsn: str, tmp_path: Path
) -> None:
    async def prepare_owner() -> UUID:
        await apply_migrations(postgres_dsn, ROOT / "migrations")
        engine = create_engine(
            postgres_dsn,
            pool_size=1,
            pool_timeout=3.0,
            command_timeout=3.0,
        )
        sessions = create_sessionmaker(engine)
        try:
            owner_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
            return owner_id
        finally:
            await engine.dispose()

    owner_id = asyncio.run(prepare_owner())
    parts = urlsplit(postgres_dsn)
    sslmode = parse_qs(parts.query).get("sslmode", [None])[0]
    config = InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": parts.hostname,
                "postgres_port": parts.port or 5432,
                "postgres_database": parts.path.lstrip("/") or "postgres",
                "postgres_username": parts.username or "postgres",
                "postgres_password": parts.password,
                "postgres_sslmode": sslmode,
                "timezone": "Asia/Seoul",
                "chat_keys_ref": tmp_path / "chat-keys.json",
                "active_key_version": 1,
                "vapid_keys_ref": tmp_path / "vapid-keys.json",
            }
        ),
    )
    config_path = tmp_path / "config.yaml"
    write_install_config(config_path, config)
    fixed = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)

    async def scenario() -> None:
        runtime = await notify.build_runtime(config, config_path=config_path)
        try:
            engine = create_engine(
                postgres_dsn,
                pool_size=1,
                pool_timeout=3.0,
                command_timeout=3.0,
            )
            sessions = create_sessionmaker(engine)
            try:
                policy_store = PostgresNotificationPolicyStore(sessions)
                await policy_store.set(
                    owner_id,
                    NotificationPolicy(
                        quiet_hours=QuietHours(
                            enabled=True,
                            start=time(22, 0),
                            end=time(7, 0),
                        )
                    ),
                    expected_version=0,
                    now=fixed,
                )
                assert runtime.reload_policy is not None
                await runtime.reload_policy()

                assert runtime.worker.service.timezone == ZoneInfo("Asia/Seoul")
                assert (
                    runtime.worker.service.routing(
                        "NORMAL", now=fixed
                    ).deferred_by_quiet_hours
                    is True
                )

                timezone_store = PostgresServerTimezoneStore(sessions)
                record = await timezone_store.get()
                assert record is not None
                await timezone_store.update_with_yaml(
                    "America/New_York",
                    expected_version=record.version,
                    config_path=config_path,
                )
                assert runtime.reload_policy is not None
                await runtime.reload_policy()

                assert runtime.worker.service.timezone == ZoneInfo("America/New_York")
                assert (
                    runtime.worker.service.routing(
                        "NORMAL", now=fixed
                    ).deferred_by_quiet_hours
                    is False
                )

                stored_policy, _version = await policy_store.get(owner_id)
                assert stored_policy.quiet_hours == QuietHours(
                    enabled=True,
                    start=time(22, 0),
                    end=time(7, 0),
                )
            finally:
                await engine.dispose()
        finally:
            await runtime.close()

    asyncio.run(scenario())
