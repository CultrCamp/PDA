"""Seam: send-only sidechannel mail path connected to notification delivery (ADR-021)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from pda_api.main import create_app
from pda_mail import (
    MailAccount,
    MailAccountCreate,
    MailAccountService,
    MailClientError,
    MailDraft,
    MailOperation,
    MailPolicyDenied,
    MailRepository,
    MailSender,
    MailSendResult,
    MailService,
    SidechannelMailDispatcher,
    SmtpEndpoint,
)
from pda_mail.model import MailCredentials
from pda_mail.sidechannel import SidechannelMailOutcome
from pda_notifications.model import Notification, NotificationCreate
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.mail import PostgresMailStore
from pda_persistence.mail_memory import InMemoryMailStore
from pda_persistence.notifications import PostgresNotificationStore
from pda_persistence.schema import owner
from pda_persistence.settings import ChatCipher

ORIGIN = "http://testserver"


def _account_payload(mode: str = "smtp", **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "label": f"sidechannel-{mode}",
        "mode": mode,
        "enabled": True,
        "access": {"read": False, "write": False},
        "smtp": {
            "host": "smtp.example.test",
            "port": 587,
            "username": "sender@example.test",
            "password": "smtp-secret",
        },
        "imap": {
            "host": "imap.example.test",
            "port": 993,
            "username": "reader@example.test",
            "password": "imap-secret",
        },
    }
    if mode == "smtp":
        payload["imap"] = {}
    elif mode == "imap":
        payload["smtp"] = {}
    payload.update(overrides)
    return payload


class FakeSender:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[SmtpEndpoint, object, EmailMessage]] = []

    async def send(self, endpoint: SmtpEndpoint, credentials, message) -> None:
        await asyncio.sleep(0)
        self.calls.append((endpoint, credentials, message))
        if self.error is not None:
            raise self.error


class SpyMailService(MailService):
    """Records whether the policy layer let a call reach the mail library."""

    def __init__(
        self,
        repository: MailRepository,
        *,
        sender: MailSender | None = None,
    ) -> None:
        super().__init__(repository, sender=sender)
        self.send_calls: list[MailDraft] = []

    async def send(
        self, owner_id: UUID, account_id: UUID, draft: MailDraft
    ) -> MailSendResult:
        self.send_calls.append(draft)
        return await super().send(owner_id, account_id, draft)


@dataclass(frozen=True, slots=True)
class Harness:
    owner_id: UUID
    account: MailAccount
    accounts: MailAccountService
    sender: FakeSender
    notifications: NotificationService
    notification: Notification
    mail: SpyMailService
    dispatcher: SidechannelMailDispatcher


async def _setup(
    *,
    allowlist: tuple[str, ...] = ("ops@example.test",),
    mode: str = "smtp",
    sender_error: Exception | None = None,
    **overrides: object,
) -> Harness:
    owner_id = uuid4()
    store = InMemoryMailStore()
    accounts = MailAccountService(store)
    account = await accounts.create_account(
        owner_id, MailAccountCreate.model_validate(_account_payload(mode, **overrides))
    )
    for address in allowlist:
        await accounts.add_allowlist(owner_id, address)
    notifications = NotificationService(InMemoryNotificationStore())
    notification = await notifications.create(
        owner_id,
        NotificationCreate(
            severity="HIGH",
            type="monitor.alert",
            source_ref="incident:1",
            summary="synthetic alert body",
            dedup_key="alert-1",
        ),
    )
    sender = FakeSender(error=sender_error)
    mail = SpyMailService(store, sender=sender)
    dispatcher = SidechannelMailDispatcher(accounts, mail, notifications)
    return Harness(
        owner_id=owner_id,
        account=account,
        accounts=accounts,
        sender=sender,
        notifications=notifications,
        notification=notification,
        mail=mail,
        dispatcher=dispatcher,
    )


async def _deliver(
    harness: Harness,
    *,
    recipients: tuple[str, ...] = ("ops@example.test",),
    subject: str = "PDA alert",
    body: str = "synthetic alert body",
    account_id: UUID | None = None,
):
    return await harness.dispatcher.deliver(
        harness.owner_id,
        harness.notification.id,
        account_id=account_id or harness.account.id,
        recipients=recipients,
        subject=subject,
        body=body,
    )


def test_sidechannel_deliver_sends_mail_and_records_delivery() -> None:
    async def scenario() -> None:
        harness = await _setup()
        outcome = await _deliver(harness, recipients=("OPS@Example.Test",))
        assert outcome.status == "sent"
        assert outcome.error is None
        assert outcome.recipient_count == 1
        assert outcome.message_id
        assert len(harness.mail.send_calls) == 1
        assert len(harness.sender.calls) == 1
        endpoint, credentials, message = harness.sender.calls[0]
        assert endpoint == SmtpEndpoint(host="smtp.example.test", port=587, tls=True)
        assert credentials == MailCredentials("sender@example.test", "smtp-secret")
        assert message["To"] == "ops@example.test"
        assert message["Subject"] == "PDA alert"
        assert "synthetic alert body" in message.get_content()

        deliveries = await harness.notifications.list_deliveries(
            harness.owner_id, harness.notification.id
        )
        assert len(deliveries) == 1
        record = deliveries[0]
        assert record.channel == "smtp"
        assert record.status == "sent"
        assert record.destination_ref == str(harness.account.id)
        assert record.error_redacted is None
        assert record.sent_at is not None
        refreshed = await harness.notifications.get(
            harness.owner_id, harness.notification.id
        )
        assert refreshed.delivered_at is not None

    asyncio.run(scenario())


def test_sidechannel_delivery_rejects_non_whitelisted_and_empty_allowlist() -> None:
    async def scenario() -> None:
        harness = await _setup()
        for recipients in (("intruder@example.test",), ("not-an-address",)):
            denied = await _deliver(harness, recipients=recipients)
            assert denied.status == "rejected"
            assert denied.error == "mail_recipient_not_allowed"
        assert harness.mail.send_calls == []
        assert harness.sender.calls == []
        records = await harness.notifications.list_deliveries(
            harness.owner_id, harness.notification.id
        )
        assert [record.status for record in records] == ["rejected", "rejected"]
        assert all(
            record.error_redacted == "mail_recipient_not_allowed" for record in records
        )
        assert all(record.sent_at is None for record in records)
        refreshed = await harness.notifications.get(
            harness.owner_id, harness.notification.id
        )
        assert refreshed.delivered_at is None

        empty = await _setup(allowlist=())
        empty_outcome = await _deliver(empty)
        assert empty_outcome.status == "rejected"
        assert empty_outcome.error == "mail_allowlist_empty"
        assert empty.mail.send_calls == []
        assert empty.sender.calls == []
        empty_records = await empty.notifications.list_deliveries(
            empty.owner_id, empty.notification.id
        )
        assert [record.status for record in empty_records] == ["rejected"]
        assert empty_records[0].error_redacted == "mail_allowlist_empty"

    asyncio.run(scenario())


def test_sidechannel_delivery_rejects_invalid_draft_without_sending() -> None:
    async def scenario() -> None:
        harness = await _setup()
        outcome = await _deliver(harness, subject="Hello\r\nBcc: attacker@example.test")
        assert outcome.status == "rejected"
        assert outcome.error == "mail_message_invalid"
        assert harness.mail.send_calls == []
        assert harness.sender.calls == []
        records = await harness.notifications.list_deliveries(
            harness.owner_id, harness.notification.id
        )
        assert records[0].status == "rejected"
        assert records[0].error_redacted == "mail_message_invalid"

    asyncio.run(scenario())


def test_sidechannel_delivery_records_failure_and_timeout_without_leaking(
    caplog,
) -> None:
    async def scenario() -> None:
        leaky_error = RuntimeError(
            "535 auth failed for sender@example.test with smtp-secret "
            "to ops@example.test: synthetic alert body"
        )
        harness = await _setup(sender_error=leaky_error)
        with caplog.at_level("INFO"):
            outcome = await _deliver(harness)
        assert outcome.status == "failed"
        assert outcome.error == "mail_smtp_send_failed"
        assert len(harness.mail.send_calls) == 1
        assert len(harness.sender.calls) == 1
        records = await harness.notifications.list_deliveries(
            harness.owner_id, harness.notification.id
        )
        assert len(records) == 1
        assert records[0].status == "failed"
        assert records[0].error_redacted == "mail_smtp_send_failed"
        assert records[0].sent_at is None
        refreshed = await harness.notifications.get(
            harness.owner_id, harness.notification.id
        )
        assert refreshed.delivered_at is None
        for leaked in (
            "sender@example.test",
            "ops@example.test",
            "smtp-secret",
            "synthetic alert body",
        ):
            assert leaked not in caplog.text
            assert leaked not in (records[0].error_redacted or "")

        timeout = await _setup(sender_error=MailClientError("mail_smtp_timeout"))
        timeout_outcome = await _deliver(timeout)
        assert timeout_outcome.status == "timeout"
        assert timeout_outcome.error == "mail_smtp_timeout"
        timeout_records = await timeout.notifications.list_deliveries(
            timeout.owner_id, timeout.notification.id
        )
        assert timeout_records[0].status == "timeout"
        assert timeout_records[0].error_redacted == "mail_smtp_timeout"
        assert timeout_records[0].sent_at is None

    asyncio.run(scenario())


def test_sidechannel_delivery_rejects_unsupported_or_disabled_accounts() -> None:
    async def scenario() -> None:
        unsupported = await _setup(mode="imap")
        unsupported_outcome = await _deliver(unsupported)
        assert unsupported_outcome.status == "rejected"
        assert unsupported_outcome.error == "mail_account_mode_not_supported"
        assert unsupported.mail.send_calls
        assert unsupported.sender.calls == []
        records = await unsupported.notifications.list_deliveries(
            unsupported.owner_id, unsupported.notification.id
        )
        assert records[0].status == "rejected"
        assert records[0].error_redacted == "mail_account_mode_not_supported"

        disabled = await _setup(enabled=False)
        disabled_outcome = await _deliver(disabled)
        assert disabled_outcome.status == "rejected"
        assert disabled_outcome.error == "mail_account_disabled"
        assert disabled.sender.calls == []
        disabled_records = await disabled.notifications.list_deliveries(
            disabled.owner_id, disabled.notification.id
        )
        assert disabled_records[0].status == "rejected"
        assert disabled_records[0].error_redacted == "mail_account_disabled"

        missing = await _setup()
        missing_outcome = await _deliver(missing, account_id=uuid4())
        assert missing_outcome.status == "rejected"
        assert missing_outcome.error == "mail_account_not_found"
        assert missing.sender.calls == []

    asyncio.run(scenario())


def test_sidechannel_path_policy_denies_receive_search_and_mark_read() -> None:
    async def scenario() -> None:
        harness = await _setup()
        policy = await harness.dispatcher.policy_for(harness.owner_id)
        policy.check(MailOperation.SEND)
        for operation in (
            MailOperation.SEARCH,
            MailOperation.FETCH,
            MailOperation.MARK_READ,
        ):
            with pytest.raises(MailPolicyDenied) as denied:
                policy.check(operation)
            assert denied.value.code == "mail_policy_operation_not_allowed"
        assert not hasattr(harness.dispatcher, "search")
        assert not hasattr(harness.dispatcher, "fetch")
        assert not hasattr(harness.dispatcher, "mark_read")

        empty = await _setup(allowlist=())
        empty_policy = await empty.dispatcher.policy_for(empty.owner_id)
        with pytest.raises(MailPolicyDenied) as empty_denied:
            empty_policy.check(MailOperation.SEND)
        assert empty_denied.value.code == "mail_allowlist_empty"
        assert harness.sender.calls == []

    asyncio.run(scenario())


def test_sidechannel_delivery_is_idempotent_for_already_sent_notification() -> None:
    async def scenario() -> None:
        harness = await _setup()
        first = await _deliver(harness)
        second = await _deliver(harness)
        assert first.status == "sent"
        assert second.status == "sent"
        assert second.message_id is None
        assert len(harness.mail.send_calls) == 1
        assert len(harness.sender.calls) == 1
        records = await harness.notifications.list_deliveries(
            harness.owner_id, harness.notification.id
        )
        assert len(records) == 1
        assert records[0].attempt == 1

    asyncio.run(scenario())


def test_sidechannel_delivery_serializes_concurrent_attempts() -> None:
    async def scenario() -> None:
        harness = await _setup()
        outcomes = await asyncio.gather(_deliver(harness), _deliver(harness))
        assert [outcome.status for outcome in outcomes] == ["sent", "sent"]
        assert len(harness.mail.send_calls) == 1
        assert len(harness.sender.calls) == 1
        records = await harness.notifications.list_deliveries(
            harness.owner_id, harness.notification.id
        )
        assert len(records) == 1

    asyncio.run(scenario())


def test_sidechannel_retry_after_failure_increments_attempt() -> None:
    async def scenario() -> None:
        harness = await _setup(sender_error=RuntimeError("smtp failure"))
        failed = await _deliver(harness)
        assert failed.status == "failed"
        harness.sender.error = None
        sent = await _deliver(harness)
        assert sent.status == "sent"
        assert len(harness.sender.calls) == 2
        records = await harness.notifications.list_deliveries(
            harness.owner_id, harness.notification.id
        )
        assert [record.status for record in records] == ["failed", "sent"]
        assert [record.attempt for record in records] == [1, 2]
        assert records[1].sent_at is not None

    asyncio.run(scenario())


def _api_client() -> tuple[TestClient, UUID, FakeSender, MailAccountService]:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    mail_store = InMemoryMailStore()
    accounts = MailAccountService(mail_store)
    notifications = NotificationService(InMemoryNotificationStore())
    sender = FakeSender()
    app.state.mail = mail_store
    app.state.notifications = notifications
    app.state.sidechannel_mail = SidechannelMailDispatcher(
        accounts, MailService(mail_store, sender=sender), notifications
    )
    return TestClient(app, base_url=ORIGIN), owner_id, sender, accounts


def test_notification_test_delivery_connects_sidechannel_mail_and_records_result(
    caplog,
) -> None:
    client, owner_id, sender, accounts = _api_client()

    async def seed() -> UUID:
        account = await accounts.create_account(
            owner_id,
            MailAccountCreate.model_validate(_account_payload("smtp")),
        )
        await accounts.add_allowlist(owner_id, "ops@example.test")
        return account.id

    account_id = asyncio.run(seed())
    headers = {"Origin": ORIGIN}
    with client, caplog.at_level("INFO"):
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
        body = sent.json()
        assert body["mail"]["status"] == "sent"
        assert body["mail"]["error"] is None
        assert body["notification"]["delivered_at"] is not None
        trace_id = sent.headers.get("x-trace-id")
        assert trace_id
        assert f"correlation_id={trace_id}" in caplog.text
        assert len(sender.calls) == 1
        deliveries = client.get(
            f"/api/v1/notifications/{body['notification']['id']}/deliveries"
        )
        assert deliveries.status_code == 200
        items = deliveries.json()
        assert len(items) == 1
        assert items[0]["channel"] == "smtp"
        assert items[0]["status"] == "sent"
        assert items[0]["destination_ref"] == str(account_id)

        rejected = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={
                "severity": "NORMAL",
                "summary": "synthetic alert body",
                "mail_account_id": str(account_id),
                "mail_to": ["intruder@example.test"],
            },
        )
        assert rejected.status_code == 201, rejected.text
        rejected_body = rejected.json()
        assert rejected_body["mail"]["status"] == "rejected"
        assert rejected_body["mail"]["error"] == "mail_recipient_not_allowed"
        assert len(sender.calls) == 1
        rejected_deliveries = client.get(
            f"/api/v1/notifications/{rejected_body['notification']['id']}/deliveries"
        )
        rejected_items = rejected_deliveries.json()
        assert [item["status"] for item in rejected_items] == ["rejected"]
        assert rejected_items[0]["channel"] == "smtp"

        invalid = client.post(
            "/api/v1/notifications/test",
            headers=headers,
            json={
                "severity": "NORMAL",
                "summary": "synthetic alert body",
                "mail_account_id": str(account_id),
            },
        )
        assert invalid.status_code == 422

        for leaked in (
            "sender@example.test",
            "ops@example.test",
            "smtp-secret",
            "synthetic alert body",
        ):
            assert leaked not in caplog.text


def test_notification_test_delivery_requires_configured_sidechannel_mail() -> None:
    owner_id = uuid4()

    async def authorize(_request):
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post(
            "/api/v1/notifications/test",
            headers={"Origin": ORIGIN},
            json={
                "severity": "NORMAL",
                "summary": "synthetic alert body",
                "mail_account_id": str(uuid4()),
                "mail_to": ["ops@example.test"],
            },
        )
        assert response.status_code == 503
        assert response.json()["code"] == "mail_unavailable"


def test_sidechannel_outcome_is_json_serializable() -> None:
    outcome = SidechannelMailOutcome(status="rejected", error="mail_allowlist_empty")
    assert outcome.model_dump() == {
        "status": "rejected",
        "error": "mail_allowlist_empty",
        "message_id": None,
        "recipient_count": 0,
    }


def test_sidechannel_delivery_persists_postgres_delivery_record(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_postgres(postgres_dsn))


async def _exercise_postgres(dsn: str) -> None:
    assert await apply_migrations(dsn, Path("migrations")) != []
    owner_id = uuid4()
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        mail_store = PostgresMailStore(sessions, cipher)
        accounts = MailAccountService(mail_store)
        account = await accounts.create_account(
            owner_id, MailAccountCreate.model_validate(_account_payload("smtp"))
        )
        await accounts.add_allowlist(owner_id, "ops@example.test")
        notifications = NotificationService(PostgresNotificationStore(sessions, cipher))
        notification = await notifications.create(
            owner_id,
            NotificationCreate(
                severity="HIGH",
                type="monitor.alert",
                source_ref="incident:pg",
                summary="synthetic alert body",
                dedup_key="pg-alert-1",
            ),
        )
        sender = FakeSender()
        dispatcher = SidechannelMailDispatcher(
            accounts, SpyMailService(mail_store, sender=sender), notifications
        )
        outcome = await dispatcher.deliver(
            owner_id,
            notification.id,
            account_id=account.id,
            recipients=("ops@example.test",),
            subject="PDA alert",
            body="synthetic alert body",
        )
        assert outcome.status == "sent"
        assert len(sender.calls) == 1
        records = await notifications.list_deliveries(owner_id, notification.id)
        assert len(records) == 1
        assert records[0].channel == "smtp"
        assert records[0].status == "sent"
        assert records[0].attempt == 1
        assert records[0].destination_ref == str(account.id)
        assert records[0].sent_at is not None
        refreshed = await notifications.get(owner_id, notification.id)
        assert refreshed.delivered_at is not None
    finally:
        await engine.dispose()
