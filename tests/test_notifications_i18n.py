"""Notification inbox and channel API message localization (issue #233)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from email.message import EmailMessage
from types import TracebackType
from typing import Any, Self
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_mail import MailAccountCreate, MailAccountService, MailService
from pda_mail.sidechannel import SidechannelMailDispatcher
from pda_notifications.channels.config import SmtpChannelConfig, WebhookChannelConfig
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.channels.smtp import SmtpNotificationProvider
from pda_notifications.channels.testing import MockNotificationProvider
from pda_notifications.delivery import NotificationDeliveryOrchestrator
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_persistence.i18n import SERVER_MESSAGES, translate_server_message
from pda_persistence.mail_memory import InMemoryMailStore
from pda_persistence.notifications import NotificationUnavailable

ORIGIN = "http://testserver"
LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")

NOTIFICATION_MESSAGES: dict[str, str] = {
    "notifications.test_summary": "테스트 알림입니다.",
    "notifications.not_found": "요청한 항목을 찾을 수 없습니다.",
    "notifications.policy_version_conflict": "알림 설정 버전을 확인해 주세요.",
    "notifications.mail_unavailable": "메일 발송 경로를 사용할 수 없습니다.",
    "notifications.storage_unavailable": "알림 저장소에 연결할 수 없습니다.",
    "notifications.channel_version_conflict": "알림 채널 설정 버전을 확인해 주세요.",
    "notifications.channel_not_configured": "알림 채널이 설정되지 않았습니다.",
    "notifications.target_not_allowed": "허용되지 않은 대상 주소입니다.",
    "notifications.email_subject": "[PDA] {severity} 알림",
}


def test_notification_messages_translate_all_locales() -> None:
    for key, korean in NOTIFICATION_MESSAGES.items():
        assert SERVER_MESSAGES["ko"][key] == korean
        assert translate_server_message(key) == korean
        assert translate_server_message(key, "ko") == korean
        for locale in LOCALES:
            assert key in SERVER_MESSAGES[locale]
            expected = translate_server_message(key, locale)
            assert expected != key
            assert expected.strip()
            if locale != "ko":
                assert expected != korean

    assert (
        translate_server_message("notifications.email_subject", "ko", severity="HIGH")
        == "[PDA] HIGH 알림"
    )
    assert (
        translate_server_message("notifications.email_subject", "en", severity="HIGH")
        == "[PDA] HIGH notification"
    )
    assert (
        translate_server_message(
            "notifications.email_subject", "ja", severity="CRITICAL"
        )
        == "[PDA] CRITICAL 通知"
    )


def _validator(
    mapping: dict[str, set[str]] | None = None,
) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set((mapping or {}).get(host, {"93.184.216.34"}))

    return SafeDestinationValidator(resolve_ips=resolve)


def _app(
    *, store: InMemoryNotificationStore | None = None
) -> tuple[FastAPI, UUID, InMemoryNotificationStore]:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    notification_store = store or InMemoryNotificationStore()
    service = NotificationService(notification_store)
    validator = _validator()
    app.state.notification_store = notification_store
    app.state.notifications = service
    app.state.notification_channel_store = notification_store
    app.state.notification_destination_validator = validator
    app.state.notification_orchestrator = NotificationDeliveryOrchestrator(
        notification_store, service=service, validator=validator
    )
    return app, owner_id, notification_store


class _UnavailableStore(InMemoryNotificationStore):
    async def create(self, owner_id, data, now, *, trace_id=None):
        raise NotificationUnavailable


def test_notifications_api_error_messages_follow_server_locale() -> None:
    app, _owner_id, _store = _app()
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value

            missing = client.post(
                f"/api/v1/notifications/{uuid4()}/read", headers=headers
            )
            assert missing.status_code == 404
            assert missing.json()["code"] == "not_found"
            assert missing.json()["message"] == translate_server_message(
                "notifications.not_found", locale
            )

            stale = client.put(
                "/api/v1/settings/notifications",
                headers=headers,
                json={"expected_version": 1},
            )
            assert stale.status_code == 409
            assert stale.json()["code"] == "notification_policy_conflict"
            assert stale.json()["message"] == translate_server_message(
                "notifications.policy_version_conflict", locale
            )

            mail = client.post(
                "/api/v1/notifications/test",
                headers=headers,
                json={
                    "severity": "NORMAL",
                    "mail_account_id": str(uuid4()),
                    "mail_to": ["ops@example.test"],
                },
            )
            assert mail.status_code == 503
            assert mail.json()["code"] == "mail_unavailable"
            assert mail.json()["message"] == translate_server_message(
                "notifications.mail_unavailable", locale
            )


def test_notifications_storage_error_follows_server_locale() -> None:
    app, _owner_id, _store = _app(store=_UnavailableStore())
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            response = client.post(
                "/api/v1/notifications/test",
                headers=headers,
                json={"severity": "NORMAL", "summary": "unavailable"},
            )
            assert response.status_code == 503
            assert response.json()["code"] == "storage_unavailable"
            assert response.json()["message"] == translate_server_message(
                "notifications.storage_unavailable", locale
            )


def test_notification_test_default_summary_follows_server_locale() -> None:
    app, _owner_id, _store = _app()
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            created = client.post(
                "/api/v1/notifications/test",
                headers=headers,
                json={"severity": "NORMAL"},
            )
            assert created.status_code == 201, created.text
            assert created.json()["notification"]["summary"] == (
                translate_server_message("notifications.test_summary", locale)
            )


def test_notification_channel_errors_follow_server_locale() -> None:
    headers = {"Origin": ORIGIN}
    for locale in LOCALES:
        app, _owner_id, _store = _app()
        app.state.current_locale = lambda value=locale: value
        with TestClient(app, base_url=ORIGIN) as client:
            conflict = client.put(
                "/api/v1/settings/notifications/channels/smtp",
                headers=headers,
                json={
                    "expected_version": 1,
                    "enabled": True,
                    "host": "smtp.example.test",
                    "port": 587,
                    "tls": True,
                    "from_address": "owner@example.test",
                },
            )
            assert conflict.status_code == 409
            assert conflict.json()["code"] == "notification_channel_conflict"
            assert conflict.json()["message"] == translate_server_message(
                "notifications.channel_version_conflict", locale
            )

            unconfigured = client.post(
                "/api/v1/settings/notifications/channels/webhook/test",
                headers=headers,
                json={"severity": "HIGH"},
            )
            assert unconfigured.status_code == 409
            assert unconfigured.json()["code"] == "notification_channel_not_configured"
            assert unconfigured.json()["message"] == translate_server_message(
                "notifications.channel_not_configured", locale
            )

            app.state.notification_destination_validator = _validator(
                {"hooks.example.test": {"127.0.0.1"}}
            )
            unsafe = client.put(
                "/api/v1/settings/notifications/channels/webhook",
                headers=headers,
                json={
                    "expected_version": 0,
                    "enabled": True,
                    "url": "https://hooks.example.test/notify",
                    "auth_type": "none",
                },
            )
            assert unsafe.status_code == 422
            assert unsafe.json()["code"] == "unsafe_destination"
            assert unsafe.json()["message"] == translate_server_message(
                "notifications.target_not_allowed", locale
            )

            app.state.notification_orchestrator = None
            unavailable = client.post(
                "/api/v1/settings/notifications/channels/webhook/test",
                headers=headers,
                json={},
            )
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "storage_unavailable"
            assert unavailable.json()["message"] == translate_server_message(
                "notifications.storage_unavailable", locale
            )


class _FakeSmtpConnection:
    def __init__(self, messages: list[EmailMessage]) -> None:
        self._messages = messages

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        del exc_type, exc, traceback
        return False

    async def send_message(self, message: EmailMessage) -> tuple[dict[str, Any], str]:
        self._messages.append(message)
        return {}, "OK"


def test_channel_test_messages_follow_server_locale() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    store = InMemoryNotificationStore()
    service = NotificationService(store)
    validator = _validator()
    webhook_provider = MockNotificationProvider("webhook")
    smtp_messages: list[EmailMessage] = []

    def connection_factory(**_kwargs: Any) -> _FakeSmtpConnection:
        return _FakeSmtpConnection(smtp_messages)

    smtp_provider = SmtpNotificationProvider(
        SmtpChannelConfig(
            enabled=True,
            host="smtp.example.test",
            port=587,
            tls=True,
            username="mailer",
            from_address="owner@example.test",
            include_summary=True,
        ),
        password="smtp-secret",
        validator=validator,
        connection_factory=connection_factory,
    )
    app.state.notification_store = store
    app.state.notifications = service
    app.state.notification_channel_store = store
    app.state.notification_destination_validator = validator
    app.state.notification_orchestrator = NotificationDeliveryOrchestrator(
        store,
        service=service,
        validator=validator,
        providers={"webhook": webhook_provider, "smtp": smtp_provider},
    )

    async def seed() -> None:
        now = datetime.now(UTC)
        await store.save_channel(
            owner_id,
            "webhook",
            WebhookChannelConfig(
                enabled=True,
                url="https://hooks.example.test/notify",
                include_summary=True,
            ),
            now,
        )
        await store.save_channel(
            owner_id,
            "smtp",
            SmtpChannelConfig(
                enabled=True,
                host="smtp.example.test",
                port=587,
                tls=True,
                username="mailer",
                from_address="owner@example.test",
                include_summary=True,
            ),
            now,
        )
        await store.add_smtp_allowlist(owner_id, "owner@example.test", now)

    asyncio.run(seed())
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        # The default server locale is Korean and keeps the existing copy.
        default_webhook = client.post(
            "/api/v1/settings/notifications/channels/webhook/test",
            headers=headers,
            json={"severity": "HIGH"},
        )
        assert default_webhook.status_code == 201, default_webhook.text
        assert webhook_provider.events[-1].summary == "테스트 알림입니다."
        default_smtp = client.post(
            "/api/v1/settings/notifications/channels/smtp/test",
            headers=headers,
            json={"severity": "HIGH"},
        )
        assert default_smtp.status_code == 201, default_smtp.text
        assert default_smtp.json()["status"] == "sent"
        assert smtp_messages[-1]["Subject"] == "[PDA] HIGH 알림"

        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            webhook = client.post(
                "/api/v1/settings/notifications/channels/webhook/test",
                headers=headers,
                json={"severity": "HIGH"},
            )
            assert webhook.status_code == 201, webhook.text
            expected_summary = translate_server_message(
                "notifications.test_summary", locale
            )
            assert webhook.json()["notification"]["summary"] == expected_summary
            assert webhook_provider.events[-1].summary == expected_summary

            smtp = client.post(
                "/api/v1/settings/notifications/channels/smtp/test",
                headers=headers,
                json={"severity": "HIGH"},
            )
            assert smtp.status_code == 201, smtp.text
            assert smtp.json()["status"] == "sent"
            expected_subject = translate_server_message(
                "notifications.email_subject", locale, severity="HIGH"
            )
            assert smtp_messages[-1]["Subject"] == expected_subject
            assert expected_summary in smtp_messages[-1].get_content()


class _RecordingSender:
    def __init__(self) -> None:
        self.messages: list[Any] = []

    async def send(self, endpoint: Any, credentials: Any, message: Any) -> None:
        del endpoint, credentials
        self.messages.append(message)


def test_notification_email_subject_follows_server_locale() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    mail_store = InMemoryMailStore()
    accounts = MailAccountService(mail_store)
    notifications = NotificationService(InMemoryNotificationStore())
    sender = _RecordingSender()
    app.state.mail = mail_store
    app.state.notifications = notifications
    app.state.sidechannel_mail = SidechannelMailDispatcher(
        accounts, MailService(mail_store, sender=sender), notifications
    )

    async def seed() -> UUID:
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

    account_id = asyncio.run(seed())
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            sent = client.post(
                "/api/v1/notifications/test",
                headers=headers,
                json={
                    "severity": "HIGH",
                    "summary": "synthetic alert body",
                    "mail_account_id": str(account_id),
                    "mail_to": ["ops@example.test"],
                },
            )
            assert sent.status_code == 201, sent.text
            assert sent.json()["mail"]["status"] == "sent"
            assert sender.messages[-1]["Subject"] == translate_server_message(
                "notifications.email_subject", locale, severity="HIGH"
            )
