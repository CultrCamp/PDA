"""Seam S5: notification channel configuration, routing, test send, and wiring."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_api.setup import (
    _build_server_config,
    _merge_notifications_block,
    _notifications_block_from_server,
    _read_notifications_block,
    _server_prefill,
    _write_install_config_preserving_notifications,
)
from pda_api.tools import install_tools
from pda_mail import MailAccountCreate, MailAccountService, MailService
from pda_mail.sidechannel import SidechannelMailDispatcher
from pda_notifications.channels.base import NotificationProvider
from pda_notifications.channels.config import (
    ChannelKind,
    MqttSeedConfig,
    NotificationRouting,
    NotificationsConfig,
    SmtpSeedConfig,
    WebhookSeedConfig,
)
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.channels.testing import MockNotificationProvider
from pda_notifications.delivery import NotificationDeliveryOrchestrator
from pda_notifications.policy import RoutingDecision
from pda_notifications.push import PushDispatcher, PushOutcome
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import (
    InstallConfig,
    InstallProviderConfig,
    load_install_config,
    write_install_config,
)
from pda_persistence.mail_memory import InMemoryMailStore
from pda_persistence.notifications import NotificationUnavailable

ORIGIN = "http://testserver"
SECRETS = (
    "smtp-secret-1",
    "webhook-secret-1",
    "mqtt-secret-1",
)


def _validator(
    mapping: dict[str, set[str]] | None = None,
) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set((mapping or {}).get(host, {"93.184.216.34"}))

    return SafeDestinationValidator(resolve_ips=resolve)


@dataclass
class _Harness:
    app: FastAPI
    client: TestClient
    owner_id: UUID
    store: InMemoryNotificationStore
    service: NotificationService
    orchestrator: NotificationDeliveryOrchestrator
    validator: SafeDestinationValidator


def _harness(
    *,
    mapping: dict[str, set[str]] | None = None,
    providers: Mapping[ChannelKind, NotificationProvider] | None = None,
    validator: SafeDestinationValidator | None = None,
    store: InMemoryNotificationStore | None = None,
    owner_id: UUID | None = None,
) -> _Harness:
    owner_id = owner_id or uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    notification_store = store or InMemoryNotificationStore()
    service = NotificationService(notification_store)
    destination_validator = validator or _validator(mapping)
    orchestrator = NotificationDeliveryOrchestrator(
        notification_store,
        service=service,
        validator=destination_validator,
        providers=providers,
    )
    app.state.notification_store = notification_store
    app.state.notifications = service
    app.state.notification_channel_store = notification_store
    app.state.notification_orchestrator = orchestrator
    app.state.notification_destination_validator = destination_validator
    return _Harness(
        app=app,
        client=TestClient(app, base_url=ORIGIN),
        owner_id=owner_id,
        store=notification_store,
        service=service,
        orchestrator=orchestrator,
        validator=destination_validator,
    )


def _seed(
    store: InMemoryNotificationStore,
    owner_id: UUID,
    *,
    routing: NotificationRouting | None = None,
    allowlist: tuple[str, ...] = (),
) -> None:
    async def run() -> None:
        now = datetime.now(UTC)
        if routing is not None:
            await store.set_routing(owner_id, routing, now)
        for address in allowlist:
            await store.add_smtp_allowlist(owner_id, address, now)

    asyncio.run(run())


def _smtp_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "expected_version": 0,
        "enabled": True,
        "host": "smtp.example.test",
        "port": 587,
        "tls": True,
        "username": "mailer",
        "from_address": "owner@example.test",
        "include_summary": False,
        "allow_private_network": False,
    }
    payload.update(overrides)
    return payload


def _webhook_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "expected_version": 0,
        "enabled": True,
        "url": "https://hooks.example.test/notify",
        "auth_type": "bearer",
        "header_name": None,
        "include_summary": False,
        "allow_private_network": False,
    }
    payload.update(overrides)
    return payload


def _mqtt_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "expected_version": 0,
        "enabled": True,
        "host": "mqtt.example.test",
        "port": 8883,
        "tls": True,
        "topic": "pda/notifications",
        "qos": 1,
        "retain": False,
        "client_id": "pda-client",
        "username": "mqtt-user",
        "include_summary": False,
        "allow_private_network": False,
    }
    payload.update(overrides)
    return payload


def _routing_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "direct": {
            "CRITICAL": ["webhook"],
            "HIGH": [],
            "NORMAL": [],
            "LOW": [],
            "SILENT": [],
        },
        "fallback": {
            "CRITICAL": ["mqtt"],
            "HIGH": [],
            "NORMAL": [],
            "LOW": [],
            "SILENT": [],
        },
        "timeout_seconds": 15,
        "max_attempts": 4,
        "base_delay_seconds": 45,
        "max_delay_seconds": 1800,
        "expires_after_seconds": 7200,
        "jitter_ratio": 0.35,
    }
    payload.update(overrides)
    return payload


def test_channels_api_requires_authentication_and_origin() -> None:
    with TestClient(create_app(), base_url=ORIGIN) as anonymous:
        assert (
            anonymous.get("/api/v1/settings/notifications/channels").status_code == 401
        )
        assert (
            anonymous.put(
                "/api/v1/settings/notifications/channels/smtp",
                json=_smtp_payload(),
            ).status_code
            == 401
        )
        assert (
            anonymous.get("/api/v1/settings/notifications/routing").status_code == 401
        )
        assert (
            anonymous.put(
                "/api/v1/settings/notifications/routing",
                json={"expected_version": 0, "routing": _routing_payload()},
            ).status_code
            == 401
        )
        assert (
            anonymous.post(
                "/api/v1/settings/notifications/channels/webhook/test", json={}
            ).status_code
            == 401
        )

    harness = _harness()
    with harness.client:
        assert (
            harness.client.get("/api/v1/settings/notifications/channels").status_code
            == 200
        )
        assert (
            harness.client.put(
                "/api/v1/settings/notifications/channels/smtp",
                json=_smtp_payload(),
            ).status_code
            == 403
        )
        assert (
            harness.client.put(
                "/api/v1/settings/notifications/routing",
                json={"expected_version": 0, "routing": _routing_payload()},
            ).status_code
            == 403
        )
        assert (
            harness.client.post(
                "/api/v1/settings/notifications/channels/webhook/test", json={}
            ).status_code
            == 403
        )


def test_get_channels_defaults_and_never_exposes_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = _harness()
    headers = {"Origin": ORIGIN}
    with caplog.at_level(logging.DEBUG), harness.client:
        initial = harness.client.get("/api/v1/settings/notifications/channels")
        assert initial.status_code == 200, initial.text
        body = initial.json()
        assert set(body) == {
            "channels",
            "routing",
            "routing_version",
            "allowlist",
            "allowlist_empty",
        }
        assert set(body["channels"]) == {"smtp", "webhook", "mqtt"}
        smtp = body["channels"]["smtp"]
        assert smtp == {
            "kind": "smtp",
            "enabled": False,
            "configured": False,
            "host": "",
            "port": 587,
            "tls": True,
            "username": None,
            "from_address": None,
            "include_summary": False,
            "allow_private_network": False,
            "has_password": False,
            "version": 0,
            "updated_at": None,
        }
        webhook = body["channels"]["webhook"]
        assert webhook == {
            "kind": "webhook",
            "enabled": False,
            "configured": False,
            "url": "",
            "auth_type": "none",
            "header_name": None,
            "include_summary": False,
            "allow_private_network": False,
            "has_secret": False,
            "version": 0,
            "updated_at": None,
        }
        mqtt = body["channels"]["mqtt"]
        assert mqtt == {
            "kind": "mqtt",
            "enabled": False,
            "configured": False,
            "host": "",
            "port": 8883,
            "tls": True,
            "topic": "",
            "qos": 1,
            "retain": False,
            "client_id": None,
            "username": None,
            "include_summary": False,
            "allow_private_network": False,
            "has_password": False,
            "version": 0,
            "updated_at": None,
        }
        assert body["routing_version"] == 0
        assert body["allowlist"] == []
        assert body["allowlist_empty"] is True
        assert body["routing"]["fallback"]["CRITICAL"] == ["smtp", "webhook", "mqtt"]
        assert body["routing"]["direct"]["HIGH"] == []

        saved_smtp = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(password=SECRETS[0]),
        )
        saved_webhook = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(secret=SECRETS[1]),
        )
        saved_mqtt = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(password=SECRETS[2]),
        )
        assert saved_smtp.status_code == 200, saved_smtp.text
        assert saved_webhook.status_code == 200, saved_webhook.text
        assert saved_mqtt.status_code == 200, saved_mqtt.text
        assert saved_smtp.json()["has_password"] is True
        assert saved_smtp.json()["configured"] is True
        assert saved_smtp.json()["version"] == 1
        assert saved_smtp.json()["updated_at"] is not None
        assert saved_webhook.json()["has_secret"] is True
        assert saved_webhook.json()["version"] == 1
        assert saved_mqtt.json()["has_password"] is True
        assert saved_mqtt.json()["version"] == 1

        refreshed = harness.client.get("/api/v1/settings/notifications/channels")
        assert refreshed.status_code == 200
        for secret in SECRETS:
            assert secret not in refreshed.text
            assert secret not in saved_smtp.text
            assert secret not in saved_webhook.text
            assert secret not in saved_mqtt.text
            assert secret not in caplog.text
        assert "password" not in refreshed.json()["channels"]["smtp"]
        assert "password" not in refreshed.json()["channels"]["mqtt"]
        assert "secret" not in refreshed.json()["channels"]["webhook"]

    async def secrets() -> tuple[str | None, str | None, str | None]:
        return (
            await harness.store.get_channel_secret(harness.owner_id, "smtp"),
            await harness.store.get_channel_secret(harness.owner_id, "webhook"),
            await harness.store.get_channel_secret(harness.owner_id, "mqtt"),
        )

    assert asyncio.run(secrets()) == SECRETS


def test_put_channel_write_only_secret_keep_replace_clear_and_validation() -> None:
    harness = _harness()
    headers = {"Origin": ORIGIN}
    with harness.client:
        created = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(password="first-smtp"),
        )
        assert created.status_code == 200, created.text
        assert created.json()["has_password"] is True

        kept = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(expected_version=1, host="smtp2.example.test"),
        )
        assert kept.status_code == 200, kept.text
        assert kept.json()["version"] == 2
        assert kept.json()["has_password"] is True

        replaced = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(expected_version=2, password="second-smtp"),
        )
        assert replaced.status_code == 200, replaced.text
        assert replaced.json()["has_password"] is True

        cleared = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(expected_version=3, clear_credentials=True),
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["version"] == 4
        assert cleared.json()["has_password"] is False

        both = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(
                expected_version=4, password="both", clear_credentials=True
            ),
        )
        assert both.status_code == 422
        assert both.json()["code"] == "invalid_request"

        empty = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(expected_version=4, password=""),
        )
        assert empty.status_code == 422
        assert empty.json()["code"] == "invalid_request"

        stale = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(expected_version=0),
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "notification_channel_conflict"

        invalid_host = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(expected_version=4, host="bad host"),
        )
        assert invalid_host.status_code == 422
        assert invalid_host.json()["code"] == "invalid_request"

        unknown = harness.client.put(
            "/api/v1/settings/notifications/channels/unknown",
            headers=headers,
            json=_smtp_payload(expected_version=0),
        )
        assert unknown.status_code == 422
        assert unknown.json()["code"] == "invalid_request"

        # Webhook: keep/replace/clear_secret and validation.
        webhook = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(secret="first-webhook"),
        )
        assert webhook.status_code == 200, webhook.text
        assert webhook.json()["has_secret"] is True
        kept_webhook = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(expected_version=1),
        )
        assert kept_webhook.status_code == 200
        assert kept_webhook.json()["has_secret"] is True
        replaced_webhook = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(expected_version=2, secret="second-webhook"),
        )
        assert replaced_webhook.status_code == 200
        assert replaced_webhook.json()["has_secret"] is True
        cleared_webhook = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(expected_version=3, clear_secret=True),
        )
        assert cleared_webhook.status_code == 200
        assert cleared_webhook.json()["has_secret"] is False
        both_webhook = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(expected_version=4, secret="both", clear_secret=True),
        )
        assert both_webhook.status_code == 422
        empty_webhook = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(expected_version=4, secret=""),
        )
        assert empty_webhook.status_code == 422
        bad_header = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(
                expected_version=4, auth_type="header", header_name=None
            ),
        )
        assert bad_header.status_code == 422
        bad_url = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(
                expected_version=4, url="https://hooks.example.test/notify?x=1"
            ),
        )
        assert bad_url.status_code == 422

        # MQTT: keep/replace/clear_credentials and validation.
        mqtt = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(password="first-mqtt"),
        )
        assert mqtt.status_code == 200, mqtt.text
        assert mqtt.json()["has_password"] is True
        kept_mqtt = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(expected_version=1),
        )
        assert kept_mqtt.status_code == 200
        assert kept_mqtt.json()["has_password"] is True
        replaced_mqtt = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(expected_version=2, password="second-mqtt"),
        )
        assert replaced_mqtt.status_code == 200
        cleared_mqtt = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(expected_version=3, clear_credentials=True),
        )
        assert cleared_mqtt.status_code == 200
        assert cleared_mqtt.json()["has_password"] is False
        both_mqtt = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(
                expected_version=4, password="both", clear_credentials=True
            ),
        )
        assert both_mqtt.status_code == 422
        empty_mqtt = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(expected_version=4, password=""),
        )
        assert empty_mqtt.status_code == 422
        bad_topic = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(expected_version=4, topic="pda/+/notifications"),
        )
        assert bad_topic.status_code == 422

    async def secrets() -> tuple[str | None, str | None, str | None]:
        return (
            await harness.store.get_channel_secret(harness.owner_id, "smtp"),
            await harness.store.get_channel_secret(harness.owner_id, "webhook"),
            await harness.store.get_channel_secret(harness.owner_id, "mqtt"),
        )

    assert asyncio.run(secrets()) == (None, None, None)


def test_put_channel_rejects_unsafe_destination_without_persisting() -> None:
    harness = _harness(
        mapping={
            "hooks.example.test": {"127.0.0.1"},
            "smtp.example.test": {"10.0.0.5"},
            "mqtt.example.test": {"169.254.169.254"},
        }
    )
    headers = {"Origin": ORIGIN}
    with harness.client:
        webhook = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(secret="hook-secret"),
        )
        assert webhook.status_code == 422, webhook.text
        assert webhook.json()["code"] == "unsafe_destination"
        smtp = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(password="smtp-secret"),
        )
        assert smtp.status_code == 422, smtp.text
        assert smtp.json()["code"] == "unsafe_destination"
        mqtt = harness.client.put(
            "/api/v1/settings/notifications/channels/mqtt",
            headers=headers,
            json=_mqtt_payload(password="mqtt-secret"),
        )
        assert mqtt.status_code == 422, mqtt.text
        assert mqtt.json()["code"] == "unsafe_destination"
        plaintext = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(
                host="smtp.example.test",
                port=25,
                tls=False,
                allow_private_network=False,
            ),
        )
        assert plaintext.status_code == 422
        assert plaintext.json()["code"] == "unsafe_destination"

        channels = harness.client.get("/api/v1/settings/notifications/channels")
        assert channels.status_code == 200
        body = channels.json()
        for kind in ("smtp", "webhook", "mqtt"):
            assert body["channels"][kind]["version"] == 0
            assert body["channels"][kind]["configured"] is False
        for secret in ("hook-secret", "smtp-secret", "mqtt-secret"):
            assert secret not in webhook.text
            assert secret not in smtp.text
            assert secret not in mqtt.text

    private_harness = _harness(mapping={"hooks.example.test": {"127.0.0.1"}})
    with private_harness.client:
        allowed = private_harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(allow_private_network=True),
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["allow_private_network"] is True


def test_routing_get_put_versioning_and_validation() -> None:
    harness = _harness()
    headers = {"Origin": ORIGIN}
    with harness.client:
        initial = harness.client.get("/api/v1/settings/notifications/routing")
        assert initial.status_code == 200
        assert initial.json()["version"] == 0
        assert initial.json()["routing"]["direct"]["CRITICAL"] == []

        saved = harness.client.put(
            "/api/v1/settings/notifications/routing",
            headers=headers,
            json={"expected_version": 0, "routing": _routing_payload()},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["version"] == 1
        assert saved.json()["routing"]["direct"]["CRITICAL"] == ["webhook"]
        assert saved.json()["routing"]["fallback"]["CRITICAL"] == ["mqtt"]
        assert saved.json()["routing"]["timeout_seconds"] == 15

        refreshed = harness.client.get("/api/v1/settings/notifications/routing")
        assert refreshed.json()["version"] == 1
        assert refreshed.json()["routing"]["max_attempts"] == 4

        stale = harness.client.put(
            "/api/v1/settings/notifications/routing",
            headers=headers,
            json={"expected_version": 0, "routing": _routing_payload()},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "notification_channel_conflict"

        invalid_cases = [
            _routing_payload(
                direct={
                    "CRITICAL": ["webhook"],
                    "HIGH": ["webhook"],
                    "NORMAL": [],
                    "LOW": [],
                    "SILENT": [],
                },
                fallback={
                    "CRITICAL": [],
                    "HIGH": ["webhook"],
                    "NORMAL": [],
                    "LOW": [],
                    "SILENT": [],
                },
            ),
            _routing_payload(direct={"CRITICAL": ["sms"]}),
            _routing_payload(direct={"CRITICAL": ["webhook", "webhook"]}),
            _routing_payload(base_delay_seconds=100, max_delay_seconds=10),
            _routing_payload(jitter_ratio=1.5),
            _routing_payload(direct={"UNKNOWN": ["webhook"]}),
        ]
        for routing in invalid_cases:
            response = harness.client.put(
                "/api/v1/settings/notifications/routing",
                headers=headers,
                json={"expected_version": 1, "routing": routing},
            )
            assert response.status_code == 422, response.text
            assert response.json()["code"] == "invalid_request"

        still = harness.client.get("/api/v1/settings/notifications/routing")
        assert still.json()["version"] == 1

        second = harness.client.put(
            "/api/v1/settings/notifications/routing",
            headers=headers,
            json={
                "expected_version": 1,
                "routing": _routing_payload(timeout_seconds=20),
            },
        )
        assert second.status_code == 200
        assert second.json()["version"] == 2
        assert second.json()["routing"]["timeout_seconds"] == 20


def test_routing_version_persists_across_app_restart() -> None:
    harness = _harness()
    headers = {"Origin": ORIGIN}
    with harness.client:
        saved = harness.client.put(
            "/api/v1/settings/notifications/routing",
            headers=headers,
            json={"expected_version": 0, "routing": _routing_payload()},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["version"] == 1

    restarted = _harness(store=harness.store, owner_id=harness.owner_id)
    with restarted.client:
        current = restarted.client.get("/api/v1/settings/notifications/routing")
        assert current.status_code == 200
        assert current.json()["version"] == 1
        assert current.json()["routing"]["direct"]["CRITICAL"] == ["webhook"]

        stale = restarted.client.put(
            "/api/v1/settings/notifications/routing",
            headers=headers,
            json={"expected_version": 0, "routing": _routing_payload()},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "notification_channel_conflict"

        next_update = restarted.client.put(
            "/api/v1/settings/notifications/routing",
            headers=headers,
            json={
                "expected_version": 1,
                "routing": _routing_payload(timeout_seconds=20),
            },
        )
        assert next_update.status_code == 200, next_update.text
        assert next_update.json()["version"] == 2
        assert next_update.json()["routing"]["timeout_seconds"] == 20


def test_channel_and_routing_writes_append_audit_without_secrets() -> None:
    harness = _harness()
    headers = {"Origin": ORIGIN}
    secret = "audit-webhook-secret-1"
    with harness.client:
        created = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(secret=secret),
        )
        assert created.status_code == 200, created.text
        cleared = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(expected_version=1, clear_secret=True),
        )
        assert cleared.status_code == 200, cleared.text
        routing = harness.client.put(
            "/api/v1/settings/notifications/routing",
            headers=headers,
            json={"expected_version": 0, "routing": _routing_payload()},
        )
        assert routing.status_code == 200, routing.text

    async def audit():
        return await harness.store.list_audit(harness.owner_id)

    entries = asyncio.run(audit())
    assert [entry.event for entry in entries] == [
        "channel.updated",
        "channel.updated",
        "routing.updated",
    ]
    assert entries[0].channel == "webhook"
    assert entries[1].channel == "webhook"
    assert entries[2].channel is None
    dumped = " ".join(entry.model_dump_json() for entry in entries)
    assert secret not in dumped
    assert "hooks.example.test" not in dumped


def test_channel_test_send_records_delivery_and_audit() -> None:
    provider = MockNotificationProvider("webhook")
    harness = _harness(providers={"webhook": provider})
    headers = {"Origin": ORIGIN}
    with harness.client:
        unconfigured = harness.client.post(
            "/api/v1/settings/notifications/channels/webhook/test",
            headers=headers,
            json={"severity": "HIGH"},
        )
        assert unconfigured.status_code == 409
        assert unconfigured.json()["code"] == "notification_channel_not_configured"

        configured = harness.client.put(
            "/api/v1/settings/notifications/channels/webhook",
            headers=headers,
            json=_webhook_payload(secret="hook-secret", include_summary=True),
        )
        assert configured.status_code == 200, configured.text

        tested = harness.client.post(
            "/api/v1/settings/notifications/channels/webhook/test",
            headers=headers,
            json={"severity": "HIGH"},
        )
        assert tested.status_code == 201, tested.text
        body = tested.json()
        assert set(body) == {
            "notification",
            "channel",
            "status",
            "error",
            "recipient_count",
            "sent_count",
        }
        assert body["channel"] == "webhook"
        assert body["status"] == "sent"
        assert body["error"] is None
        assert body["recipient_count"] == 1
        assert body["sent_count"] == 1
        assert body["notification"]["type"] == "notification.channel_test"
        assert body["notification"]["delivered_at"] is not None
        assert "hook-secret" not in tested.text
        assert len(provider.events) == 1
        assert provider.events[0].summary == "테스트 알림입니다."

        deliveries = harness.client.get(
            f"/api/v1/notifications/{body['notification']['id']}/deliveries"
        )
        assert deliveries.status_code == 200
        items = deliveries.json()
        assert [(item["channel"], item["status"]) for item in items] == [
            ("webhook", "sent")
        ]

        async def audit():
            return await harness.store.list_audit(harness.owner_id)

        entries = asyncio.run(audit())
        assert [entry.event for entry in entries] == [
            "channel.updated",
            "channel.test_sent",
        ]
        assert entries[0].channel == "webhook"
        assert entries[1].channel == "webhook"
        assert entries[1].notification_id == UUID(body["notification"]["id"])
        assert entries[1].detail == "sent"

        harness.app.state.notification_destination_validator = _validator(
            {"hooks.example.test": {"127.0.0.1"}}
        )
        unsafe = harness.client.post(
            "/api/v1/settings/notifications/channels/webhook/test",
            headers=headers,
            json={},
        )
        assert unsafe.status_code == 422
        assert unsafe.json()["code"] == "unsafe_destination"

        harness.app.state.notification_orchestrator = None
        unavailable = harness.client.post(
            "/api/v1/settings/notifications/channels/webhook/test",
            headers=headers,
            json={},
        )
        assert unavailable.status_code == 503
        assert unavailable.json()["code"] == "storage_unavailable"

        unknown = harness.client.post(
            "/api/v1/settings/notifications/channels/unknown/test",
            headers=headers,
            json={},
        )
        assert unknown.status_code == 422
        assert unknown.json()["code"] == "invalid_request"


def test_channel_test_send_smtp_allowlist_and_unavailable_store() -> None:
    smtp_provider = MockNotificationProvider("smtp")
    harness = _harness(providers={"smtp": smtp_provider})
    _seed(harness.store, harness.owner_id)
    headers = {"Origin": ORIGIN}
    with harness.client:
        configured = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(password="smtp-secret"),
        )
        assert configured.status_code == 200, configured.text
        rejected = harness.client.post(
            "/api/v1/settings/notifications/channels/smtp/test",
            headers=headers,
            json={},
        )
        assert rejected.status_code == 201, rejected.text
        assert rejected.json()["status"] == "rejected"
        assert rejected.json()["error"] == "smtp_recipient_not_allowed"
        assert rejected.json()["recipient_count"] == 0
        assert rejected.json()["sent_count"] == 0
        assert smtp_provider.events == []

    allowlisted = _harness(providers={"smtp": smtp_provider})
    with allowlisted.client:
        added = allowlisted.client.post(
            "/api/v1/mail/allowlist",
            headers=headers,
            json={"address": "Owner@Example.Test"},
        )
        assert added.status_code == 201, added.text
        configured = allowlisted.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(),
        )
        assert configured.status_code == 200
        sent = allowlisted.client.post(
            "/api/v1/settings/notifications/channels/smtp/test",
            headers=headers,
            json={"severity": "CRITICAL"},
        )
        assert sent.status_code == 201, sent.text
        assert sent.json()["status"] == "sent"
        assert sent.json()["sent_count"] == 1
        assert smtp_provider.events[-1].recipient == "owner@example.test"

    class _UnavailableStore(InMemoryNotificationStore):
        async def get_channel(self, *args, **kwargs):
            raise NotificationUnavailable

    unavailable_store = _UnavailableStore()
    unavailable = _harness(store=unavailable_store)
    with unavailable.client:
        response = unavailable.client.post(
            "/api/v1/settings/notifications/channels/smtp/test",
            headers=headers,
            json={},
        )
        assert response.status_code == 503
        assert response.json()["code"] == "storage_unavailable"


class _FakePushDispatcher(PushDispatcher):
    def __init__(self, outcome: PushOutcome) -> None:
        self.outcome = outcome
        self.calls: list[tuple[UUID, UUID]] = []
        self.routings: list[RoutingDecision | None] = []

    async def deliver(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        routing: RoutingDecision | None = None,
    ) -> PushOutcome:
        self.calls.append((owner_id, notification_id))
        self.routings.append(routing)
        return self.outcome


def test_notifications_test_schedules_direct_only_on_push_success_and_fallback_on_failure() -> (
    None
):
    routing = NotificationRouting(
        direct={"HIGH": ("webhook",)},
        fallback={"HIGH": ("mqtt",)},
    )
    harness = _harness()
    _seed(harness.store, harness.owner_id, routing=routing)
    headers = {"Origin": ORIGIN}
    with harness.client:
        for kind, payload in (
            ("webhook", _webhook_payload()),
            ("mqtt", _mqtt_payload()),
        ):
            configured = harness.client.put(
                f"/api/v1/settings/notifications/channels/{kind}",
                headers=headers,
                json=payload,
            )
            assert configured.status_code == 200, configured.text

        success_push = _FakePushDispatcher(PushOutcome(sent=1, failed=0, deactivated=0))
        harness.app.state.push_dispatcher = success_push
        succeeded = harness.client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "HIGH", "summary": "push ok"},
        )
        assert succeeded.status_code == 201, succeeded.text
        assert succeeded.json()["push"]["sent"] == 1
        assert succeeded.json()["scheduled_channels"] == ["webhook"]
        assert len(success_push.routings) == 1
        assert success_push.routings[0] is not None
        assert success_push.routings[0].severity == "HIGH"

        async def tasks_for(notification_id: UUID):
            return await harness.store.list_tasks(
                harness.owner_id, notification_id=notification_id
            )

        success_tasks = asyncio.run(
            tasks_for(UUID(succeeded.json()["notification"]["id"]))
        )
        assert [task.channel for task in success_tasks] == ["webhook"]

        failed_push = _FakePushDispatcher(PushOutcome(sent=0, failed=1, deactivated=0))
        harness.app.state.push_dispatcher = failed_push
        failed = harness.client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "HIGH", "summary": "push failed"},
        )
        assert failed.status_code == 201, failed.text
        assert failed.json()["push"]["sent"] == 0
        assert failed.json()["scheduled_channels"] == ["webhook", "mqtt"]

        failed_tasks = asyncio.run(tasks_for(UUID(failed.json()["notification"]["id"])))
        assert [task.channel for task in failed_tasks] == ["webhook", "mqtt"]

        # No push dispatcher means push.sent == 0; direct + fallback are scheduled.
        harness.app.state.push_dispatcher = None
        no_push = harness.client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={"severity": "HIGH", "summary": "no push"},
        )
        assert no_push.status_code == 201, no_push.text
        assert no_push.json()["push"]["sent"] == 0
        assert no_push.json()["scheduled_channels"] == ["webhook", "mqtt"]


def test_notifications_test_preserves_legacy_mail_delivery() -> None:
    class _Sender:
        def __init__(self) -> None:
            self.calls = []

        async def send(self, endpoint, credentials, message) -> None:
            self.calls.append((endpoint, credentials, message))

    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    mail_store = InMemoryMailStore()
    accounts = MailAccountService(mail_store)
    notification_store = InMemoryNotificationStore()
    notifications = NotificationService(notification_store)
    sender = _Sender()
    app.state.mail = mail_store
    app.state.notification_store = notification_store
    app.state.notifications = notifications
    app.state.sidechannel_mail = SidechannelMailDispatcher(
        accounts, MailService(mail_store, sender=sender), notifications
    )
    app.state.notification_channel_store = notification_store
    app.state.notification_orchestrator = NotificationDeliveryOrchestrator(
        notification_store, service=notifications, validator=_validator()
    )
    app.state.notification_destination_validator = _validator()

    async def seed_account() -> UUID:
        account = await accounts.create_account(
            owner_id,
            MailAccountCreate.model_validate(
                {
                    "label": "sidechannel",
                    "mode": "smtp",
                    "enabled": True,
                    "access": {"read": False, "write": False},
                    "smtp": {
                        "host": "smtp.example.test",
                        "port": 587,
                        "username": "sender@example.test",
                        "password": "smtp-secret",
                    },
                    "imap": {},
                }
            ),
        )
        await accounts.add_allowlist(owner_id, "ops@example.test")
        return account.id

    account_id = asyncio.run(seed_account())
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        sent = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={
                "severity": "HIGH",
                "summary": "legacy mail",
                "mail_account_id": str(account_id),
                "mail_to": ["ops@example.test"],
            },
        )
        assert sent.status_code == 201, sent.text
        body = sent.json()
        assert body["mail"]["status"] == "sent"
        assert body["scheduled_channels"] == []
        assert len(sender.calls) == 1

        invalid_pair = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={
                "severity": "HIGH",
                "summary": "legacy mail",
                "mail_account_id": str(account_id),
            },
        )
        assert invalid_pair.status_code == 422


def test_permission_separation_and_allowlist_read_only() -> None:
    harness = _harness()
    _seed(harness.store, harness.owner_id, allowlist=("Owner@Example.Test",))
    headers = {"Origin": ORIGIN}
    with harness.client:
        configured = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(password="system-smtp-secret"),
        )
        assert configured.status_code == 200, configured.text

        mail_accounts = harness.client.get("/api/v1/mail/accounts")
        assert mail_accounts.status_code == 200
        assert mail_accounts.json()["items"] == []

        channels = harness.client.get("/api/v1/settings/notifications/channels")
        assert channels.status_code == 200
        body = channels.json()
        assert body["allowlist"] == ["owner@example.test"]
        assert body["allowlist_empty"] is False

        mutation = harness.client.put(
            "/api/v1/settings/notifications/channels/smtp",
            headers=headers,
            json=_smtp_payload(expected_version=1, allowlist=["intruder@example.test"]),
        )
        assert mutation.status_code == 422
        assert mutation.json()["code"] == "invalid_request"

        allowlist_route = harness.client.post(
            "/api/v1/settings/notifications/channels/allowlist",
            headers=headers,
            json={"address": "intruder@example.test"},
        )
        assert allowlist_route.status_code in (404, 405, 422)
        after = harness.client.get("/api/v1/settings/notifications/channels").json()
        assert after["allowlist"] == ["owner@example.test"]

        # The shared mail recipient allowlist is surfaced read-only here.
        shared_add = harness.client.post(
            "/api/v1/mail/allowlist",
            headers=headers,
            json={"address": "shared@example.test"},
        )
        assert shared_add.status_code == 201, shared_add.text
        shared = harness.client.get("/api/v1/settings/notifications/channels")
        assert shared.status_code == 200
        assert shared.json()["allowlist"] == ["shared@example.test"]
        assert shared.json()["allowlist_empty"] is False

        # The notification channel API does not register AI tool boundaries.
        install_tools(harness.app, cast(Any, SimpleNamespace()))
        assert not any(
            "notification" in name for name in harness.app.state.tools.registry.tools
        )

    async def mail_accounts_count() -> int:
        return len(await harness.app.state.mail.list_accounts(harness.owner_id))

    assert asyncio.run(mail_accounts_count()) == 0

    source = (
        Path(__file__).resolve().parents[1]
        / "apps"
        / "api"
        / "src"
        / "pda_api"
        / "notification_channels.py"
    ).read_text(encoding="utf-8")
    for forbidden in (
        "pda_agent_runtime",
        "pda_providers",
        "pda_mcp",
        "ToolRegistry",
        "pda_security",
    ):
        assert forbidden not in source


def test_server_prefill_and_setup_helpers_preserve_notifications_without_exposing_secrets(
    tmp_path: Path,
) -> None:
    notifications = NotificationsConfig(
        smtp=SmtpSeedConfig(
            enabled=True,
            host="smtp.example.test",
            from_address="owner@example.test",
            password="seed-smtp-secret",
        ),
        webhook=WebhookSeedConfig(
            enabled=True,
            url="https://hooks.example.test/notify",
            auth_type="bearer",
            secret="seed-webhook-secret",
        ),
        mqtt=MqttSeedConfig(
            enabled=True,
            host="mqtt.example.test",
            topic="pda/notifications",
            password="seed-mqtt-secret",
        ),
    )
    block = _notifications_block_from_server(
        cast(ServerEnvConfig, SimpleNamespace(notifications=notifications))
    )
    assert isinstance(block, dict)
    assert block["smtp"]["password"] == "seed-smtp-secret"
    assert block["webhook"]["secret"] == "seed-webhook-secret"
    assert block["mqtt"]["password"] == "seed-mqtt-secret"

    server = SimpleNamespace(
        origin=ORIGIN,
        timezone="Asia/Seoul",
        auth_mode="enforce",
        postgres_host="db.example.test",
        postgres_port=5432,
        postgres_database="app",
        postgres_username="user",
        postgres_password="pg-secret",
        postgres_sslmode=None,
        redis_host=None,
        redis_port=6379,
        redis_db=0,
        redis_username=None,
        redis_password=None,
        redis_tls=False,
        notifications=notifications,
    )
    prefill = _server_prefill(cast(ServerEnvConfig, server))
    dumped = prefill.model_dump_json()
    for secret in (
        "seed-smtp-secret",
        "seed-webhook-secret",
        "seed-mqtt-secret",
    ):
        assert secret not in dumped
    assert "notifications" not in dumped

    path = tmp_path / "config.yaml"
    path.write_text(
        "schema_version: 1\nserver:\n  notifications:\n    smtp:\n"
        "      password: raw-smtp-secret\nproviders: []\n",
        encoding="utf-8",
    )
    preserved = _read_notifications_block(path)
    assert preserved is not None
    assert preserved[0] == "server"
    preserved_block = preserved[1]
    assert isinstance(preserved_block, dict)
    assert preserved_block["smtp"]["password"] == "raw-smtp-secret"

    merged: dict[str, Any] = {"server": {"origin": ORIGIN}}
    _merge_notifications_block(merged, "server", {"smtp": {"host": "x"}})
    assert merged["server"]["notifications"] == {"smtp": {"host": "x"}}

    # Setup writes the notifications block back verbatim including write-only
    # seed secrets.
    https_origin = "https://testserver"
    server_config = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "app",
            "postgres_username": "user",
            "origin": https_origin,
            "timezone": "Asia/Seoul",
            "notifications": block,
        }
    )
    rebuilt = _build_server_config(
        server_config,
        SimpleNamespace(
            origin=https_origin,
            timezone="Asia/Seoul",
            postgres=SimpleNamespace(
                host="db.example.test",
                port=5432,
                database="app",
                username="user",
                password=None,
                sslmode=None,
            ),
            redis=None,
        ),
    )
    assert rebuilt.notifications is not None
    assert rebuilt.notifications.smtp is not None
    assert rebuilt.notifications.smtp.password == "seed-smtp-secret"

    target = tmp_path / "write.yaml"
    config = InstallConfig(server=rebuilt)
    _write_install_config_preserving_notifications(target, config, ("server", block))
    loaded = load_install_config(target)
    assert loaded.server.notifications is not None
    assert loaded.server.notifications.smtp is not None
    assert loaded.server.notifications.smtp.password == "seed-smtp-secret"
    assert "seed-smtp-secret" in target.read_text(encoding="utf-8")


def test_setup_preserves_existing_notifications_block_in_written_yaml(
    tmp_path: Path,
) -> None:
    """Direct write helper round-trip when notifications are unsupported/supported."""
    https_origin = "https://testserver"
    config = InstallConfig(
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": "db.example.test",
                "postgres_database": "app",
                "postgres_username": "user",
                "origin": https_origin,
                "timezone": "Asia/Seoul",
            }
        ),
        providers=(
            InstallProviderConfig(
                provider_key="primary",
                endpoint="https://llm.example.test/v1",
                api_key="provider-secret",
            ),
        ),
    )
    target = tmp_path / "config.yaml"
    write_install_config(target, config)
    assert load_install_config(target).providers[0].api_key == "provider-secret"
    assert "notifications" not in target.read_text(encoding="utf-8")

    block = {
        "smtp": {
            "enabled": True,
            "host": "smtp.example.test",
            "from_address": "owner@example.test",
            "password": "keep-secret",
        }
    }
    _write_install_config_preserving_notifications(target, config, ("server", block))
    loaded = load_install_config(target)
    assert loaded.server.notifications is not None
    assert loaded.server.notifications.smtp is not None
    assert loaded.server.notifications.smtp.password == "keep-secret"
    assert "keep-secret" in target.read_text(encoding="utf-8")


def test_install_notifications_without_channels_store_keeps_legacy_behavior() -> None:
    """Existing notification routes still work when the channel store is absent."""
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    store = InMemoryNotificationStore()
    app.state.notification_store = store
    app.state.notifications = NotificationService(store)
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post(
            "/api/v1/notifications/test",
            headers={"Origin": ORIGIN},
            json={"severity": "NORMAL", "summary": "legacy"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["scheduled_channels"] == []
