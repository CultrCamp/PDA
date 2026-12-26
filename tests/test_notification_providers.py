"""Seam S2: channel config, providers (SMTP/webhook/MQTT), and factory."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any, Literal, Self
from uuid import uuid4

import httpx2
import pytest
from aiosmtplib.errors import (
    SMTPAuthenticationError,
    SMTPConnectTimeoutError,
    SMTPDataError,
    SMTPServerDisconnected,
)

from pda_notifications.channels.base import DeliveryResult, NotificationEnvelope
from pda_notifications.channels.config import (
    ChannelKind,
    MqttChannelConfig,
    MqttSeedConfig,
    NotificationChannelConflict,
    NotificationChannelRecord,
    NotificationRouting,
    NotificationsConfig,
    SmtpChannelConfig,
    SmtpSeedConfig,
    WebhookChannelConfig,
    WebhookSeedConfig,
    normalize_email_address,
)
from pda_notifications.channels.factory import build_provider
from pda_notifications.channels.mqtt import MqttNotificationProvider
from pda_notifications.channels.mqtt_wire import (
    PACKET_CONNACK,
    PACKET_CONNECT,
    PACKET_DISCONNECT,
    MqttProtocolError,
    decode_connack,
    decode_puback,
    decode_publish,
    decode_remaining_length,
    decode_utf8_string,
    encode_connect,
    encode_disconnect,
    encode_puback,
    encode_publish,
    encode_remaining_length,
    read_packet,
)
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_notifications.channels.smtp import SmtpNotificationProvider
from pda_notifications.channels.testing import MockNotificationProvider
from pda_notifications.channels.webhook import WebhookNotificationProvider
from pda_notifications.store import InMemoryNotificationStore

_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _validator(
    mapping: dict[str, set[str]] | None = None, *, extra_ports: tuple[int, ...] = ()
) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set((mapping or {}).get(host, {"93.184.216.34"}))

    return SafeDestinationValidator(
        extra_allowed_ports=extra_ports, resolve_ips=resolve
    )


def _envelope(
    *,
    recipient: str | None = None,
    summary: str | None = None,
    dedup_key: str = "incident:1:opened",
) -> NotificationEnvelope:
    return NotificationEnvelope(
        notification_id=uuid4(),
        owner_id=uuid4(),
        severity="HIGH",
        type="incident.opened",
        created_at=_NOW,
        deep_link="/app/inbox",
        dedup_key=dedup_key,
        summary=summary,
        recipient=recipient,
    )


def _record(kind: ChannelKind, config) -> NotificationChannelRecord:
    return NotificationChannelRecord(
        id=uuid4(),
        owner_id=uuid4(),
        kind=kind,
        enabled=True,
        configured=True,
        config=config,
        has_secret=False,
        version=1,
        created_at=_NOW,
        updated_at=_NOW,
    )


# --- configuration / model validation ---


def test_webhook_config_validates_auth_and_header_names() -> None:
    valid = WebhookChannelConfig(
        enabled=True,
        url="https://hooks.example.test/notify",
        auth_type="header",
        header_name="X-PDA-Token",
    )
    assert valid.header_name == "X-PDA-Token"
    for bad_name in (
        "Host",
        "content-length",
        "Transfer-Encoding",
        "Connection",
        "Content-Type",
        "Idempotency-Key",
        "User-Agent",
        "Authorization",
        "X-PDA-Notification-Id",
        "bad name",
        "",
    ):
        with pytest.raises(ValueError):
            WebhookChannelConfig(auth_type="header", header_name=bad_name)
    for auth_type in ("none", "bearer"):
        with pytest.raises(ValueError):
            WebhookChannelConfig(auth_type=auth_type, header_name="X-Token")
    with pytest.raises(ValueError):
        WebhookChannelConfig(url="http://hooks.example.test/notify")
    assert (
        WebhookChannelConfig(
            url="http://hooks.example.test/notify", allow_private_network=True
        ).url
        == "http://hooks.example.test/notify"
    )
    for bad_url in (
        "https://user:pass@hooks.example.test/notify",
        "https://hooks.example.test/notify?x=1",
        "https://hooks.example.test/notify#frag",
        "ftp://hooks.example.test/notify",
    ):
        with pytest.raises(ValueError):
            WebhookChannelConfig(url=bad_url)


def test_mqtt_config_validates_topic_and_qos() -> None:
    assert MqttChannelConfig(topic="pda/notifications").topic == "pda/notifications"
    for bad_topic in ("a/+/b", "a/#", "$SYS/x", "a\x00b", "x" * 65536):
        with pytest.raises(ValueError):
            MqttChannelConfig(topic=bad_topic)
    with pytest.raises(ValueError):
        MqttChannelConfig.model_validate({"qos": 2})
    assert MqttChannelConfig(qos=0).qos == 0


def test_smtp_config_validates_host_and_from_address() -> None:
    config = SmtpChannelConfig(
        host="SMTP.Example.Test", from_address="Owner@Example.Test"
    )
    assert config.host == "smtp.example.test"
    assert config.from_address == "owner@example.test"
    with pytest.raises(ValueError):
        SmtpChannelConfig(host="smtp.example.test/path")
    with pytest.raises(ValueError):
        SmtpChannelConfig(from_address="not-an-address")
    assert normalize_email_address("  Owner@Example.Test ") == "owner@example.test"
    for bad in (
        "a@b@c",
        "a b@c.test",
        "<a@b.test>",
        "a@b.test, c@d.test",
        "a@-bad.test",
    ):
        with pytest.raises(ValueError):
            normalize_email_address(bad)


def test_routing_defaults_and_validators() -> None:
    routing = NotificationRouting()
    for severity in ("CRITICAL", "HIGH", "NORMAL", "LOW", "SILENT"):
        assert routing.direct[severity] == ()
    for severity in ("CRITICAL", "HIGH", "NORMAL"):
        assert routing.fallback[severity] == ("smtp", "webhook", "mqtt")
    for severity in ("LOW", "SILENT"):
        assert routing.fallback[severity] == ()
    assert routing.timeout_seconds == 10
    assert routing.max_attempts == 3
    assert routing.base_delay_seconds == 30
    assert routing.max_delay_seconds == 900
    assert routing.expires_after_seconds == 3600
    assert routing.jitter_ratio == 0.2

    with pytest.raises(ValueError):
        NotificationRouting(direct={"HIGH": ("webhook", "webhook")})
    with pytest.raises(ValueError):
        NotificationRouting(
            direct={"HIGH": ("webhook",)},
            fallback={"HIGH": ("webhook",)},
        )
    with pytest.raises(ValueError):
        NotificationRouting(base_delay_seconds=100, max_delay_seconds=10)
    with pytest.raises(ValueError):
        NotificationRouting(timeout_seconds=0)
    with pytest.raises(ValueError):
        NotificationRouting(timeout_seconds=121)
    with pytest.raises(ValueError):
        NotificationRouting(jitter_ratio=1.5)

    partial = NotificationRouting(
        direct={"CRITICAL": ("webhook",)}, fallback={"CRITICAL": ("mqtt",)}
    )
    assert partial.direct["HIGH"] == ()
    assert partial.fallback["HIGH"] == ()
    assert partial.fallback["CRITICAL"] == ("mqtt",)


def test_seed_configs_keep_secrets_write_only() -> None:
    config = NotificationsConfig(
        smtp=SmtpSeedConfig(
            enabled=True,
            host="smtp.example.test",
            from_address="owner@example.test",
            password="smtp-s3cr3t",
        ),
        webhook=WebhookSeedConfig(
            enabled=True,
            url="https://hooks.example.test/notify",
            auth_type="bearer",
            secret="webhook-s3cr3t",
        ),
        mqtt=MqttSeedConfig(
            enabled=True,
            host="mqtt.example.test",
            topic="pda/notifications",
            password="mqtt-s3cr3t",
        ),
    )
    dumped = json.dumps(config.model_dump(mode="json"))
    rendered = repr(config)
    for secret in ("smtp-s3cr3t", "webhook-s3cr3t", "mqtt-s3cr3t"):
        assert secret not in dumped
        assert secret not in rendered
    assert config.smtp is not None and config.smtp.password == "smtp-s3cr3t"


def test_channel_record_never_exposes_secret() -> None:
    owner = uuid4()
    store = InMemoryNotificationStore()
    config = SmtpChannelConfig(
        enabled=True,
        host="smtp.example.test",
        from_address="owner@example.test",
    )

    async def run() -> None:
        first = await store.save_channel(
            owner, "smtp", config, _NOW, secret="channel-s3cr3t"
        )
        assert first.has_secret is True
        assert first.configured is True
        assert first.version == 1
        assert "channel-s3cr3t" not in first.model_dump_json()
        assert "password" not in first.config.model_dump()
        assert await store.get_channel_secret(owner, "smtp") == "channel-s3cr3t"

        updated = await store.save_channel(
            owner, "smtp", config, _NOW, expected_version=1
        )
        assert updated.version == 2
        assert updated.id == first.id
        assert updated.has_secret is True
        assert await store.get_channel_secret(owner, "smtp") == "channel-s3cr3t"

        with pytest.raises(NotificationChannelConflict):
            await store.save_channel(owner, "smtp", config, _NOW, expected_version=1)

        cleared = await store.save_channel(
            owner, "smtp", config, _NOW, clear_secret=True
        )
        assert cleared.has_secret is False
        assert await store.get_channel_secret(owner, "smtp") is None

    asyncio.run(run())

    with pytest.raises(ValueError):
        NotificationChannelRecord(
            id=uuid4(),
            owner_id=uuid4(),
            kind="smtp",
            enabled=True,
            configured=True,
            config=WebhookChannelConfig(url="https://hooks.example.test/x"),
            has_secret=False,
            version=1,
            created_at=_NOW,
            updated_at=_NOW,
        )


# --- SMTP provider ---


class _FakeSmtpConnection:
    def __init__(self, *, send_impl=None, enter_error: Exception | None = None) -> None:
        self._send_impl = send_impl
        self._enter_error = enter_error
        self.messages: list[EmailMessage] = []

    async def __aenter__(self) -> Self:
        if self._enter_error is not None:
            raise self._enter_error
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        del exc_type, exc, tb
        return False

    async def send_message(self, message: EmailMessage):
        self.messages.append(message)
        if self._send_impl is not None:
            return self._send_impl(message)
        return {}, "OK"


type _SendImpl = Callable[[EmailMessage], Any]


def _smtp_provider(
    *,
    config: SmtpChannelConfig | None = None,
    send_impl: _SendImpl | None = None,
    enter_error: Exception | None = None,
    password: str | None = "smtp-pass",
    validator: SafeDestinationValidator | None = None,
    socket_factory=None,
):
    cfg = config or SmtpChannelConfig(
        enabled=True,
        host="smtp.example.test",
        port=587,
        tls=True,
        from_address="from@example.test",
        username="smtp-user",
    )
    connection = _FakeSmtpConnection(send_impl=send_impl, enter_error=enter_error)
    captured: list[dict[str, object]] = []

    def connection_factory(**kwargs):
        captured.append(kwargs)
        return connection

    provider = SmtpNotificationProvider(
        cfg,
        password=password,
        validator=validator or _validator(),
        socket_factory=socket_factory,
        connection_factory=connection_factory,
    )
    return provider, connection, captured


def test_smtp_success_uses_sock_without_port_and_generic_body() -> None:
    provider, connection, captured = _smtp_provider()

    async def run() -> None:
        result = await provider.send(
            _envelope(recipient="owner@example.test", summary="비밀 요약")
        )
        assert result.outcome == "sent"
        assert result.recipient_count == 1
        assert result.provider_id == "smtp"
        kwargs = captured[0]
        assert "port" not in kwargs
        assert "sock" in kwargs
        assert kwargs["hostname"] == "smtp.example.test"
        assert kwargs["use_tls"] is False
        assert kwargs["start_tls"] is True
        assert kwargs["username"] == "smtp-user"
        assert kwargs["password"] == "smtp-pass"
        assert len(connection.messages) == 1
        message = connection.messages[0]
        assert message["To"] == "owner@example.test"
        assert message["From"] == "from@example.test"
        body = message.get_content()
        assert "비밀 요약" not in body
        assert "Notification-ID:" in body

    asyncio.run(run())


def test_smtp_port_465_uses_implicit_tls_and_include_summary() -> None:
    config = SmtpChannelConfig(
        enabled=True,
        host="smtp.example.test",
        port=465,
        tls=True,
        from_address="from@example.test",
        username="smtp-user",
        include_summary=True,
    )
    provider, connection, captured = _smtp_provider(config=config)

    async def run() -> None:
        result = await provider.send(
            _envelope(recipient="owner@example.test", summary="비밀 요약")
        )
        assert result.outcome == "sent"
        assert captured[0]["use_tls"] is True
        assert captured[0]["start_tls"] is False
        assert "비밀 요약" in connection.messages[0].get_content()

    asyncio.run(run())


def test_smtp_plaintext_requires_private_network_and_pins_socket() -> None:
    config = SmtpChannelConfig(
        enabled=True,
        host="smtp.example.test",
        port=25,
        tls=False,
        from_address="from@example.test",
        allow_private_network=True,
    )
    calls: list[tuple[str, int]] = []

    class FakeSock:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    sock = FakeSock()

    async def socket_factory(ip: str, port: int, *, timeout=None):
        del timeout
        calls.append((ip, port))
        return sock

    provider, _connection, captured = _smtp_provider(
        config=config,
        password=None,
        validator=_validator({"smtp.example.test": {"10.0.0.5"}}),
        socket_factory=socket_factory,
    )

    async def run() -> None:
        result = await provider.send(_envelope(recipient="owner@example.test"))
        assert result.outcome == "sent"
        assert calls == [("10.0.0.5", 25)]
        assert captured[0]["sock"] is sock
        assert captured[0]["use_tls"] is False
        assert captured[0]["start_tls"] is False
        assert sock.closed is True

    asyncio.run(run())


def test_smtp_error_mapping() -> None:
    def auth_error(_message: EmailMessage) -> Any:
        raise SMTPAuthenticationError(535, "bad credentials")

    def rejected(_message: EmailMessage) -> Any:
        raise SMTPDataError(550, "rejected")

    def unavailable(_message: EmailMessage) -> Any:
        raise SMTPDataError(450, "try later")

    def disconnected(_message: EmailMessage) -> Any:
        raise SMTPServerDisconnected("gone")

    cases: list[tuple[_SendImpl | None, Exception | None, str, str]] = [
        (auth_error, None, "rejected", "smtp_auth_failed"),
        (None, SMTPConnectTimeoutError("timeout"), "timeout", "smtp_timeout"),
        (rejected, None, "rejected", "smtp_rejected"),
        (unavailable, None, "failed", "smtp_unavailable"),
        (disconnected, None, "unknown", "smtp_outcome_unknown"),
    ]

    async def run() -> None:
        for send_impl, enter_error, expected_outcome, expected_code in cases:
            provider, _connection, _captured = _smtp_provider(
                send_impl=send_impl, enter_error=enter_error
            )
            result = await provider.send(_envelope(recipient="owner@example.test"))
            assert result.outcome == expected_outcome, result
            assert result.error_code == expected_code, result

    asyncio.run(run())


def test_smtp_recipient_and_destination_fail_closed() -> None:
    provider, connection, captured = _smtp_provider()
    blocked_provider, _blocked_connection, _captured = _smtp_provider(
        validator=_validator({"smtp.example.test": {"10.0.0.5"}})
    )
    plaintext_config = SmtpChannelConfig(
        enabled=True,
        host="smtp.example.test",
        port=587,
        tls=False,
        from_address="from@example.test",
        username="smtp-user",
        allow_private_network=True,
    )
    credentials_provider, _c2, _c3 = _smtp_provider(
        config=plaintext_config,
        validator=_validator({"smtp.example.test": {"10.0.0.5"}}),
    )

    async def run() -> None:
        missing = await provider.send(_envelope(recipient=None))
        assert missing.outcome == "rejected"
        assert missing.error_code == "smtp_no_recipient"
        invalid = await provider.send(_envelope(recipient="not-an-email"))
        assert invalid.outcome == "rejected"
        assert invalid.error_code == "smtp_invalid_recipient"
        assert connection.messages == []
        assert captured == []

        blocked = await blocked_provider.send(_envelope(recipient="owner@example.test"))
        assert blocked.outcome == "rejected"
        assert blocked.error_code == "smtp_private_network_blocked"
        credentials = await credentials_provider.send(
            _envelope(recipient="owner@example.test")
        )
        assert credentials.outcome == "rejected"
        assert credentials.error_code == "smtp_credentials_require_tls"

    asyncio.run(run())


# --- Webhook provider ---


def _webhook_provider(
    handler,
    *,
    config: WebhookChannelConfig | None = None,
    secret: str | None = None,
    validator: SafeDestinationValidator | None = None,
    max_redirects: int = 3,
) -> WebhookNotificationProvider:
    cfg = config or WebhookChannelConfig(
        enabled=True,
        url="https://hooks.example.test/notify",
        auth_type="bearer",
    )
    return WebhookNotificationProvider(
        cfg,
        secret=secret,
        validator=validator or _validator(),
        transport=httpx2.MockTransport(handler),
        timeout_seconds=2.0,
        max_redirects=max_redirects,
    )


def test_webhook_success_sends_idempotency_and_auth_headers() -> None:
    captured: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(204)

    provider = _webhook_provider(handler, secret="webhook-token")
    event = _envelope(summary="비밀 요약")

    async def run() -> None:
        result = await provider.send(event)
        assert result.outcome == "sent"
        assert result.recipient_count == 1
        assert len(captured) == 1
        request = captured[0]
        assert request.method == "POST"
        assert str(request.url) == "https://hooks.example.test/notify"
        assert request.headers["authorization"] == "Bearer webhook-token"
        assert request.headers["idempotency-key"] == "incident:1:opened"
        assert request.headers["x-pda-notification-id"] == str(event.notification_id)
        payload = json.loads(request.content)
        assert payload["notification_id"] == str(event.notification_id)
        assert payload["severity"] == "HIGH"
        assert "summary" not in payload

    asyncio.run(run())

    captured.clear()
    summary_config = WebhookChannelConfig(
        enabled=True,
        url="https://hooks.example.test/notify",
        auth_type="none",
        include_summary=True,
    )
    summary_provider = _webhook_provider(handler, config=summary_config)

    async def run_summary() -> None:
        result = await summary_provider.send(event)
        assert result.outcome == "sent"
        payload = json.loads(captured[0].content)
        assert payload["summary"] == "비밀 요약"

    asyncio.run(run_summary())


def test_webhook_header_auth_and_secret_fail_closed() -> None:
    captured: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200)

    config = WebhookChannelConfig(
        enabled=True,
        url="https://hooks.example.test/notify",
        auth_type="header",
        header_name="X-PDA-Token",
    )
    provider = _webhook_provider(handler, config=config, secret="header-token")
    missing = _webhook_provider(handler, config=config, secret=None)
    invalid = _webhook_provider(handler, config=config, secret="bad\ntoken")

    async def run() -> None:
        sent = await provider.send(_envelope())
        assert sent.outcome == "sent"
        assert captured[0].headers["x-pda-token"] == "header-token"

        captured.clear()
        no_secret = await missing.send(_envelope())
        assert no_secret.outcome == "rejected"
        assert no_secret.error_code == "webhook_secret_missing"
        bad_secret = await invalid.send(_envelope())
        assert bad_secret.outcome == "rejected"
        assert bad_secret.error_code == "webhook_secret_invalid"
        assert captured == []

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status", "expected_outcome", "expected_code"),
    [
        (200, "sent", None),
        (202, "sent", None),
        (408, "failed", "webhook_http_408"),
        (425, "failed", "webhook_http_425"),
        (429, "failed", "webhook_http_429"),
        (500, "failed", "webhook_http_500"),
        (503, "failed", "webhook_http_503"),
        (400, "rejected", "webhook_http_400"),
        (404, "rejected", "webhook_http_404"),
    ],
)
def test_webhook_status_mapping(
    status: int, expected_outcome: str, expected_code: str | None
) -> None:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status)

    provider = _webhook_provider(handler, secret="token")

    async def run() -> None:
        result = await provider.send(_envelope())
        assert result.outcome == expected_outcome
        assert result.error_code == expected_code

    asyncio.run(run())


def test_webhook_timeout_mapping() -> None:
    async def connect_timeout(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectTimeout("connect timed out")

    async def read_timeout(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("read timed out")

    async def run() -> None:
        provider = _webhook_provider(connect_timeout, secret="token")
        result = await provider.send(_envelope())
        assert result.outcome == "timeout"
        assert result.error_code == "webhook_timeout"

        provider = _webhook_provider(read_timeout, secret="token")
        result = await provider.send(_envelope())
        assert result.outcome == "unknown"
        assert result.error_code == "webhook_outcome_unknown"

    asyncio.run(run())


def test_webhook_follows_same_origin_redirect_and_resolves_relative() -> None:
    calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx2.Response(307, headers={"location": "/v2"})
        return httpx2.Response(200)

    provider = _webhook_provider(handler, secret="token")

    async def run() -> None:
        result = await provider.send(_envelope())
        assert result.outcome == "sent"
        assert calls == [
            "https://hooks.example.test/notify",
            "https://hooks.example.test/v2",
        ]

    asyncio.run(run())


def test_webhook_blocks_cross_origin_redirect_when_auth_configured() -> None:
    calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return httpx2.Response(
            307, headers={"location": "https://other.example.test/hook"}
        )

    provider = _webhook_provider(handler, secret="token")

    async def run() -> None:
        result = await provider.send(_envelope())
        assert result.outcome == "rejected"
        assert result.error_code == "redirect_blocked"
        assert len(calls) == 1

    asyncio.run(run())


def test_webhook_allows_cross_origin_redirect_without_auth_after_revalidation() -> None:
    calls: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx2.Response(
                307, headers={"location": "https://other.example.test/hook"}
            )
        return httpx2.Response(200)

    config = WebhookChannelConfig(
        enabled=True, url="https://hooks.example.test/notify", auth_type="none"
    )
    provider = _webhook_provider(handler, config=config)

    async def run() -> None:
        result = await provider.send(_envelope())
        assert result.outcome == "sent"
        assert calls == [
            "https://hooks.example.test/notify",
            "https://other.example.test/hook",
        ]

    asyncio.run(run())


def test_webhook_blocks_https_to_http_downgrade_and_redirect_loop() -> None:
    downgrade_calls: list[str] = []

    async def downgrade_handler(request: httpx2.Request) -> httpx2.Response:
        downgrade_calls.append(str(request.url))
        return httpx2.Response(
            307, headers={"location": "http://hooks.example.test/notify"}
        )

    downgrade_config = WebhookChannelConfig(
        enabled=True,
        url="https://hooks.example.test/notify",
        auth_type="none",
        allow_private_network=True,
    )
    downgrade_provider = _webhook_provider(
        downgrade_handler,
        config=downgrade_config,
        validator=_validator({"hooks.example.test": {"10.0.0.5"}}),
    )

    loop_calls: list[str] = []

    async def loop_handler(request: httpx2.Request) -> httpx2.Response:
        loop_calls.append(str(request.url))
        return httpx2.Response(307, headers={"location": "/loop"})

    loop_provider = _webhook_provider(loop_handler, secret="token")

    blocked_redirect_calls: list[str] = []

    async def private_redirect_handler(request: httpx2.Request) -> httpx2.Response:
        blocked_redirect_calls.append(str(request.url))
        return httpx2.Response(
            307, headers={"location": "https://internal.example.test/hook"}
        )

    private_redirect_provider = _webhook_provider(
        private_redirect_handler,
        secret="token",
        validator=_validator({"internal.example.test": {"10.0.0.5"}}),
    )

    async def run() -> None:
        downgrade = await downgrade_provider.send(_envelope())
        assert downgrade.outcome == "rejected"
        assert downgrade.error_code == "redirect_blocked"
        assert len(downgrade_calls) == 1

        loop = await loop_provider.send(_envelope())
        assert loop.outcome == "rejected"
        assert loop.error_code == "redirect_blocked"
        assert len(loop_calls) == 4

        private_redirect = await private_redirect_provider.send(_envelope())
        assert private_redirect.outcome == "rejected"
        assert private_redirect.error_code == "redirect_blocked"
        assert len(blocked_redirect_calls) == 1

    asyncio.run(run())


def test_webhook_initial_destination_blocked_by_ssrf() -> None:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("blocked destination must not be called")

    provider = _webhook_provider(
        handler,
        secret="token",
        validator=_validator({"hooks.example.test": {"127.0.0.1"}}),
    )

    async def run() -> None:
        result = await provider.send(_envelope())
        assert result.outcome == "rejected"
        assert result.error_code == "loopback_blocked"

    asyncio.run(run())


# --- MQTT wire codec and provider ---


@pytest.mark.parametrize(
    "length",
    [0, 1, 127, 128, 16383, 16384, 2_097_151, 2_097_152, 268_435_455],
)
def test_mqtt_remaining_length_roundtrip(length: int) -> None:
    encoded = encode_remaining_length(length)
    assert 1 <= len(encoded) <= 4
    decoded, offset = decode_remaining_length(encoded)
    assert decoded == length
    assert offset == len(encoded)


def test_mqtt_wire_codec_roundtrips() -> None:
    connect = encode_connect(
        client_id="cid",
        username="user",
        password="pass",
        keepalive=30,
        clean_session=True,
    )
    assert connect[0] == PACKET_CONNECT << 4
    length, offset = decode_remaining_length(connect, 1)
    body = connect[offset:]
    assert len(body) == length
    assert body[0:6] == b"\x00\x04MQTT"
    assert body[6] == 4
    assert body[7] == 0xC2
    assert body[8:10] == b"\x00\x1e"
    client_id, position = decode_utf8_string(body, 10)
    assert client_id == "cid"
    username, position = decode_utf8_string(body, position)
    assert username == "user"
    password_length = int.from_bytes(body[position : position + 2], "big")
    assert body[position + 2 : position + 2 + password_length] == b"pass"

    with pytest.raises(MqttProtocolError):
        encode_connect(client_id="cid", password="pass")
    with pytest.raises(MqttProtocolError):
        encode_publish(topic="a/+/b", payload=b"x")
    with pytest.raises(MqttProtocolError):
        encode_publish(topic="a/b", payload=b"x", qos=1, packet_id=None)
    with pytest.raises(MqttProtocolError):
        encode_publish(topic="a/b", payload=b"x", qos=2, packet_id=1)  # type: ignore[arg-type]

    publish = encode_publish(
        topic="pda/notifications",
        payload=b"{}",
        qos=1,
        retain=True,
        packet_id=7,
    )
    assert publish[0] == 0x33

    async def run() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(publish)
        reader.feed_eof()
        packet = await read_packet(reader)
        assert packet.packet_type == 3
        topic, payload, packet_id, qos, retain, dup = decode_publish(packet)
        assert topic == "pda/notifications"
        assert payload == b"{}"
        assert packet_id == 7
        assert qos == 1
        assert retain is True
        assert dup is False

        reader = asyncio.StreamReader()
        reader.feed_data(b"\x20\x02\x00\x00")
        reader.feed_eof()
        connack = await read_packet(reader)
        assert connack.packet_type == PACKET_CONNACK
        assert decode_connack(connack.payload) == (False, 0)

    asyncio.run(run())

    assert decode_connack(b"\x01\x05") == (True, 5)
    with pytest.raises(MqttProtocolError):
        decode_connack(b"\x00")
    assert encode_puback(7) == b"\x40\x02\x00\x07"
    assert decode_puback(b"\x00\x07") == 7
    with pytest.raises(MqttProtocolError):
        decode_puback(b"\x00")
    assert encode_disconnect() == bytes([PACKET_DISCONNECT << 4, 0x00])


async def _start_broker(handler) -> tuple[asyncio.AbstractServer, int]:
    async def wrapped(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        with suppress(Exception):
            await handler(reader, writer)
        writer.close()
        with suppress(Exception):
            await writer.wait_closed()

    server = await asyncio.start_server(wrapped, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


def _mqtt_provider(
    port: int,
    *,
    qos: Literal[0, 1] = 1,
    include_summary: bool = False,
    allow_private_network: bool = True,
    tls: bool = False,
    timeout_seconds: float = 2.0,
) -> MqttNotificationProvider:
    config = MqttChannelConfig(
        enabled=True,
        host="127.0.0.1",
        port=8883,
        tls=tls,
        topic="pda/notifications",
        qos=qos,
        allow_private_network=allow_private_network,
        include_summary=include_summary,
    )

    async def connector(**_kwargs):
        return await asyncio.open_connection("127.0.0.1", port)

    return MqttNotificationProvider(
        config,
        validator=SafeDestinationValidator(),
        connector=connector,
        timeout_seconds=timeout_seconds,
    )


def test_mqtt_qos1_publish_waits_for_puback_and_sends_generic_payload() -> None:
    captured: list[tuple[str, bytes, int | None, int, bool]] = []

    async def handler(reader, writer) -> None:
        connect = await read_packet(reader)
        assert connect.packet_type == PACKET_CONNECT
        writer.write(b"\x20\x02\x00\x00")
        await writer.drain()
        publish = await read_packet(reader)
        topic, payload, packet_id, qos, retain, _dup = decode_publish(publish)
        captured.append((topic, payload, packet_id, qos, retain))
        assert packet_id is not None
        writer.write(encode_puback(packet_id))
        await writer.drain()
        with suppress(Exception):
            await read_packet(reader)

    async def run() -> None:
        server, port = await _start_broker(handler)
        try:
            provider = _mqtt_provider(port)
            event = _envelope(summary="비밀 요약")
            result = await provider.send(event)
            assert result.outcome == "sent"
            assert result.recipient_count == 1
            assert len(captured) == 1
            topic, payload, packet_id, qos, retain = captured[0]
            assert topic == "pda/notifications"
            assert packet_id is not None
            assert qos == 1
            assert retain is False
            decoded = json.loads(payload)
            assert decoded["notification_id"] == str(event.notification_id)
            assert "summary" not in decoded
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())


def test_mqtt_qos0_does_not_wait_for_puback_and_include_summary() -> None:
    captured: list[bytes] = []

    async def handler(reader, writer) -> None:
        await read_packet(reader)
        writer.write(b"\x20\x02\x00\x00")
        await writer.drain()
        publish = await read_packet(reader)
        topic, payload, packet_id, qos, _retain, _dup = decode_publish(publish)
        captured.append(payload)
        assert topic == "pda/notifications"
        assert packet_id is None
        assert qos == 0

    async def run() -> None:
        server, port = await _start_broker(handler)
        try:
            provider = _mqtt_provider(port, qos=0, include_summary=True)
            result = await provider.send(_envelope(summary="비밀 요약"))
            assert result.outcome == "sent"
            assert len(captured) == 1
            assert json.loads(captured[0])["summary"] == "비밀 요약"
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("return_code", "expected_outcome", "expected_code"),
    [
        (4, "rejected", "mqtt_auth_failed"),
        (5, "rejected", "mqtt_auth_failed"),
        (3, "failed", "mqtt_unavailable"),
        (1, "rejected", "mqtt_rejected"),
    ],
)
def test_mqtt_connack_error_mapping(
    return_code: int, expected_outcome: str, expected_code: str
) -> None:
    async def handler(reader, writer) -> None:
        await read_packet(reader)
        writer.write(bytes([0x20, 0x02, 0x00, return_code]))
        await writer.drain()

    async def run() -> None:
        server, port = await _start_broker(handler)
        try:
            provider = _mqtt_provider(port)
            result = await provider.send(_envelope())
            assert result.outcome == expected_outcome
            assert result.error_code == expected_code
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())


def test_mqtt_missing_puback_is_unknown_terminal() -> None:
    async def handler(reader, writer) -> None:
        await read_packet(reader)
        writer.write(b"\x20\x02\x00\x00")
        await writer.drain()
        await read_packet(reader)
        # Keep the connection open without PUBACK until the provider times out.
        with suppress(Exception):
            await reader.read(1)

    async def run() -> None:
        server, port = await _start_broker(handler)
        try:
            provider = _mqtt_provider(port, timeout_seconds=0.2)
            result = await provider.send(_envelope())
            assert result.outcome == "unknown"
            assert result.error_code == "mqtt_outcome_unknown"
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())


def test_mqtt_disconnect_and_malformed_puback_are_unknown() -> None:
    async def disconnect_handler(reader, writer) -> None:
        await read_packet(reader)
        writer.write(b"\x20\x02\x00\x00")
        await writer.drain()
        await read_packet(reader)
        writer.close()

    async def malformed_handler(reader, writer) -> None:
        await read_packet(reader)
        writer.write(b"\x20\x02\x00\x00")
        await writer.drain()
        await read_packet(reader)
        writer.write(b"\x40\x02\x00\x00")
        await writer.drain()
        with suppress(Exception):
            await read_packet(reader)

    async def run() -> None:
        for broker in (disconnect_handler, malformed_handler):
            server, port = await _start_broker(broker)
            try:
                provider = _mqtt_provider(port, timeout_seconds=2.0)
                result = await provider.send(_envelope())
                assert result.outcome == "unknown"
                assert result.error_code == "mqtt_outcome_unknown"
            finally:
                server.close()
                await server.wait_closed()

    asyncio.run(run())


def test_mqtt_plaintext_without_private_network_opt_in_is_rejected() -> None:
    async def connector(**_kwargs):
        raise AssertionError("connector must not be called")

    config = MqttChannelConfig(
        enabled=True,
        host="127.0.0.1",
        port=8883,
        tls=False,
        topic="pda/notifications",
        allow_private_network=False,
    )
    provider = MqttNotificationProvider(
        config,
        validator=SafeDestinationValidator(),
        connector=connector,
        timeout_seconds=1.0,
    )

    async def run() -> None:
        result = await provider.send(_envelope())
        assert result.outcome == "rejected"
        assert result.error_code == "mqtt_plaintext_requires_private_network"

    asyncio.run(run())


# --- factory and mock provider ---


def test_factory_builds_provider_for_each_kind() -> None:
    smtp = build_provider(
        _record(
            "smtp",
            SmtpChannelConfig(
                enabled=True,
                host="smtp.example.test",
                from_address="owner@example.test",
            ),
        ),
        validator=_validator(),
    )
    webhook = build_provider(
        _record(
            "webhook",
            WebhookChannelConfig(enabled=True, url="https://hooks.example.test/x"),
        ),
        validator=_validator(),
    )
    mqtt = build_provider(
        _record(
            "mqtt",
            MqttChannelConfig(
                enabled=True, host="mqtt.example.test", topic="pda/notifications"
            ),
        ),
        validator=_validator(),
    )
    assert isinstance(smtp, SmtpNotificationProvider)
    assert isinstance(webhook, WebhookNotificationProvider)
    assert isinstance(mqtt, MqttNotificationProvider)


def test_mock_provider_scripts_results_and_records_events() -> None:
    provider = MockNotificationProvider(
        "webhook",
        results=[DeliveryResult(outcome="failed", error_code="webhook_http_500")],
    )

    async def run() -> None:
        event = _envelope()
        first = await provider.send(event)
        assert first.outcome == "failed"
        second = await provider.send(event)
        assert second.outcome == "sent"
        assert provider.events == [event, event]

    asyncio.run(run())
