"""Notification channel, routing, allowlist, and channel test API (FR-18, #21).

System notification SMTP/Webhook/MQTT channels are independent from mail
accounts and AI tools. Secrets are write-only and never returned or logged.
"""

import inspect
import logging
import traceback
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import Body, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.exceptions import HTTPException

from pda_api.server_locale import current_locale
from pda_logging.redaction import classify_exception, sanitize_traceback_text
from pda_mail.model import MailUnavailable
from pda_mail.service import MailAccountService
from pda_notifications.channels.config import (
    CHANNEL_KINDS,
    ChannelKind,
    MqttChannelConfig,
    NotificationChannelConflict,
    NotificationChannelNotConfigured,
    NotificationChannelRecord,
    NotificationRouting,
    SmtpChannelConfig,
    WebhookChannelConfig,
    channel_is_configured,
)
from pda_notifications.channels.safe_destination import (
    SafeDestinationValidator,
    UnsafeDestinationError,
)
from pda_notifications.channels.store import NotificationDeliveryStore
from pda_notifications.delivery import NotificationDeliveryOrchestrator
from pda_notifications.model import Notification
from pda_notifications.policy import Severity
from pda_notifications.store import InMemoryNotificationStore
from pda_persistence.i18n import translate_server_message
from pda_persistence.notifications import NotificationUnavailable

logger = logging.getLogger(__name__)

_SECRET_MAX_LENGTH = 1024


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _validate_write_only_secret(
    value: str | None, clear: bool, field_name: str
) -> None:
    if value is None:
        return
    if value == "":
        raise ValueError(f"{field_name} must not be empty")
    if clear:
        raise ValueError(f"{field_name} and clear flag are mutually exclusive")
    if len(value) > _SECRET_MAX_LENGTH:
        raise ValueError(f"{field_name} is too long")
    if "\x00" in value:
        raise ValueError(f"{field_name} contains forbidden characters")


class SmtpChannelUpdate(_Input):
    expected_version: int = Field(ge=0)
    enabled: bool = False
    host: str = ""
    port: int = Field(default=587, ge=1, le=65535)
    tls: bool = True
    username: str | None = None
    from_address: str | None = None
    include_summary: bool = False
    allow_private_network: bool = False
    password: str | None = None
    clear_credentials: bool = False

    @model_validator(mode="after")
    def _secret_pair(self) -> SmtpChannelUpdate:
        _validate_write_only_secret(self.password, self.clear_credentials, "password")
        return self


class WebhookChannelUpdate(_Input):
    expected_version: int = Field(ge=0)
    enabled: bool = False
    url: str = ""
    auth_type: Literal["none", "bearer", "header"] = "none"
    header_name: str | None = None
    include_summary: bool = False
    allow_private_network: bool = False
    secret: str | None = None
    clear_secret: bool = False

    @model_validator(mode="after")
    def _secret_pair(self) -> WebhookChannelUpdate:
        _validate_write_only_secret(self.secret, self.clear_secret, "secret")
        return self


class MqttChannelUpdate(_Input):
    expected_version: int = Field(ge=0)
    enabled: bool = False
    host: str = ""
    port: int = Field(default=8883, ge=1, le=65535)
    tls: bool = True
    topic: str = ""
    qos: Literal[0, 1] = 1
    retain: bool = False
    client_id: str | None = None
    username: str | None = None
    include_summary: bool = False
    allow_private_network: bool = False
    password: str | None = None
    clear_credentials: bool = False

    @model_validator(mode="after")
    def _secret_pair(self) -> MqttChannelUpdate:
        _validate_write_only_secret(self.password, self.clear_credentials, "password")
        return self


class SmtpChannelView(_Input):
    kind: Literal["smtp"] = "smtp"
    enabled: bool
    configured: bool
    host: str
    port: int
    tls: bool
    username: str | None
    from_address: str | None
    include_summary: bool
    allow_private_network: bool
    has_password: bool
    version: int
    updated_at: datetime | None


class WebhookChannelView(_Input):
    kind: Literal["webhook"] = "webhook"
    enabled: bool
    configured: bool
    url: str
    auth_type: Literal["none", "bearer", "header"]
    header_name: str | None
    include_summary: bool
    allow_private_network: bool
    has_secret: bool
    version: int
    updated_at: datetime | None


class MqttChannelView(_Input):
    kind: Literal["mqtt"] = "mqtt"
    enabled: bool
    configured: bool
    host: str
    port: int
    tls: bool
    topic: str
    qos: Literal[0, 1]
    retain: bool
    client_id: str | None
    username: str | None
    include_summary: bool
    allow_private_network: bool
    has_password: bool
    version: int
    updated_at: datetime | None


class ChannelViews(_Input):
    smtp: SmtpChannelView
    webhook: WebhookChannelView
    mqtt: MqttChannelView


class NotificationChannelsView(_Input):
    channels: ChannelViews
    routing: NotificationRouting
    routing_version: int
    allowlist: list[str]
    allowlist_empty: bool


class NotificationRoutingView(_Input):
    routing: NotificationRouting
    version: int


class NotificationRoutingUpdate(_Input):
    expected_version: int = Field(ge=0)
    routing: NotificationRouting


class ChannelTestInput(_Input):
    severity: Severity = "NORMAL"


class ChannelTestResponse(_Input):
    notification: Notification
    channel: ChannelKind
    status: Literal["sent", "failed", "timeout", "rejected", "unknown"]
    error: str | None
    recipient_count: int
    sent_count: int


def _smtp_view(record: NotificationChannelRecord | None) -> SmtpChannelView:
    if record is None:
        config = SmtpChannelConfig()
        return SmtpChannelView(
            enabled=False,
            configured=channel_is_configured(config),
            host=config.host,
            port=config.port,
            tls=config.tls,
            username=config.username,
            from_address=config.from_address,
            include_summary=config.include_summary,
            allow_private_network=config.allow_private_network,
            has_password=False,
            version=0,
            updated_at=None,
        )
    config = record.config
    if not isinstance(config, SmtpChannelConfig):  # pragma: no cover - store invariant
        raise TypeError("channel config does not match kind")
    return SmtpChannelView(
        enabled=record.enabled,
        configured=record.configured,
        host=config.host,
        port=config.port,
        tls=config.tls,
        username=config.username,
        from_address=config.from_address,
        include_summary=config.include_summary,
        allow_private_network=config.allow_private_network,
        has_password=record.has_secret,
        version=record.version,
        updated_at=record.updated_at,
    )


def _webhook_view(record: NotificationChannelRecord | None) -> WebhookChannelView:
    if record is None:
        config = WebhookChannelConfig()
        return WebhookChannelView(
            enabled=False,
            configured=channel_is_configured(config),
            url=config.url,
            auth_type=config.auth_type,
            header_name=config.header_name,
            include_summary=config.include_summary,
            allow_private_network=config.allow_private_network,
            has_secret=False,
            version=0,
            updated_at=None,
        )
    config = record.config
    if not isinstance(config, WebhookChannelConfig):  # pragma: no cover
        raise TypeError("channel config does not match kind")
    return WebhookChannelView(
        enabled=record.enabled,
        configured=record.configured,
        url=config.url,
        auth_type=config.auth_type,
        header_name=config.header_name,
        include_summary=config.include_summary,
        allow_private_network=config.allow_private_network,
        has_secret=record.has_secret,
        version=record.version,
        updated_at=record.updated_at,
    )


def _mqtt_view(record: NotificationChannelRecord | None) -> MqttChannelView:
    if record is None:
        config = MqttChannelConfig()
        return MqttChannelView(
            enabled=False,
            configured=channel_is_configured(config),
            host=config.host,
            port=config.port,
            tls=config.tls,
            topic=config.topic,
            qos=config.qos,
            retain=config.retain,
            client_id=config.client_id,
            username=config.username,
            include_summary=config.include_summary,
            allow_private_network=config.allow_private_network,
            has_password=False,
            version=0,
            updated_at=None,
        )
    config = record.config
    if not isinstance(config, MqttChannelConfig):  # pragma: no cover
        raise TypeError("channel config does not match kind")
    return MqttChannelView(
        enabled=record.enabled,
        configured=record.configured,
        host=config.host,
        port=config.port,
        tls=config.tls,
        topic=config.topic,
        qos=config.qos,
        retain=config.retain,
        client_id=config.client_id,
        username=config.username,
        include_summary=config.include_summary,
        allow_private_network=config.allow_private_network,
        has_password=record.has_secret,
        version=record.version,
        updated_at=record.updated_at,
    )


def _channel_view(
    record: NotificationChannelRecord | None, kind: ChannelKind
) -> SmtpChannelView | WebhookChannelView | MqttChannelView:
    if kind == "smtp":
        return _smtp_view(record)
    if kind == "webhook":
        return _webhook_view(record)
    return _mqtt_view(record)


async def _validate_channel_destination(
    validator: SafeDestinationValidator,
    kind: ChannelKind,
    config: SmtpChannelConfig | WebhookChannelConfig | MqttChannelConfig,
    *,
    has_secret: bool,
) -> None:
    if isinstance(config, SmtpChannelConfig):
        if not config.host:
            return
        await validator.validate_host(
            config.host,
            config.port,
            kind="smtp",
            allow_private_network=config.allow_private_network,
            tls=config.tls,
            has_credentials=bool(config.username or has_secret),
        )
        return
    if isinstance(config, WebhookChannelConfig):
        if not config.url:
            return
        await validator.validate_url(
            config.url,
            allow_private_network=config.allow_private_network,
        )
        return
    if isinstance(config, MqttChannelConfig):
        if not config.host:
            return
        await validator.validate_host(
            config.host,
            config.port,
            kind="mqtt",
            allow_private_network=config.allow_private_network,
            tls=config.tls,
            has_credentials=bool(config.username or has_secret),
        )
        return
    raise ValueError(f"unsupported channel kind: {kind}")  # pragma: no cover


def _channel_config_from_update(
    kind: ChannelKind,
    body: SmtpChannelUpdate | WebhookChannelUpdate | MqttChannelUpdate,
) -> SmtpChannelConfig | WebhookChannelConfig | MqttChannelConfig:
    try:
        if kind == "smtp":
            assert isinstance(body, SmtpChannelUpdate)
            return SmtpChannelConfig.model_validate(
                {
                    "enabled": body.enabled,
                    "host": body.host,
                    "port": body.port,
                    "tls": body.tls,
                    "username": body.username,
                    "from_address": body.from_address,
                    "include_summary": body.include_summary,
                    "allow_private_network": body.allow_private_network,
                }
            )
        if kind == "webhook":
            assert isinstance(body, WebhookChannelUpdate)
            return WebhookChannelConfig.model_validate(
                {
                    "enabled": body.enabled,
                    "url": body.url,
                    "auth_type": body.auth_type,
                    "header_name": body.header_name,
                    "include_summary": body.include_summary,
                    "allow_private_network": body.allow_private_network,
                }
            )
        assert isinstance(body, MqttChannelUpdate)
        return MqttChannelConfig.model_validate(
            {
                "enabled": body.enabled,
                "host": body.host,
                "port": body.port,
                "tls": body.tls,
                "topic": body.topic,
                "qos": body.qos,
                "retain": body.retain,
                "client_id": body.client_id,
                "username": body.username,
                "include_summary": body.include_summary,
                "allow_private_network": body.allow_private_network,
            }
        )
    except ValidationError, ValueError:
        raise HTTPException(422) from None


def _secret_payload(
    body: SmtpChannelUpdate | WebhookChannelUpdate | MqttChannelUpdate,
) -> tuple[str | None, bool]:
    if isinstance(body, WebhookChannelUpdate):
        return body.secret, body.clear_secret
    return body.password, body.clear_credentials


def _audit_context_kwargs(
    method: Any, request: Request, owner_id: UUID
) -> dict[str, Any]:
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return {}
    if "actor_scope" not in parameters or "trace_id" not in parameters:
        return {}
    raw_trace = getattr(request.state, "trace_id", None)
    trace_id = str(raw_trace).strip() if raw_trace is not None else None
    return {
        "actor_scope": f"owner:{owner_id}",
        "trace_id": trace_id or None,
    }


def _is_channel_store(value: object) -> bool:
    return value is not None and all(
        hasattr(value, attribute)
        for attribute in (
            "save_channel",
            "get_channel",
            "list_channels",
            "get_routing",
            "set_routing",
            "get_routing_with_version",
            "set_routing_with_version",
            "list_allowlist",
        )
    )


def _resolve_channel_store(
    request: Request, *, create: bool = False
) -> NotificationDeliveryStore | None:
    state = request.app.state
    candidate = getattr(state, "notification_channel_store", None)
    if _is_channel_store(candidate):
        return candidate
    candidate = getattr(state, "notification_store", None)
    if _is_channel_store(candidate):
        return candidate
    orchestrator = getattr(state, "notification_orchestrator", None)
    if isinstance(orchestrator, NotificationDeliveryOrchestrator) and _is_channel_store(
        orchestrator.store
    ):
        return orchestrator.store
    if create:
        from pda_notifications.store import InMemoryNotificationStore

        store = InMemoryNotificationStore()
        state.notification_channel_store = store
        return store
    return None


def _resolve_orchestrator(request: Request) -> NotificationDeliveryOrchestrator | None:
    value = getattr(request.app.state, "notification_orchestrator", None)
    return value if isinstance(value, NotificationDeliveryOrchestrator) else None


def _resolve_validator(
    request: Request, orchestrator: NotificationDeliveryOrchestrator
) -> SafeDestinationValidator:
    value = getattr(request.app.state, "notification_destination_validator", None)
    if isinstance(value, SafeDestinationValidator):
        return value
    return orchestrator.validator


def _mail_account_service(request: Request) -> MailAccountService | None:
    mail = getattr(request.app.state, "mail", None)
    if isinstance(mail, MailAccountService):
        return mail
    if mail is not None and callable(getattr(mail, "list_allowlist", None)):
        return MailAccountService(mail)
    return None


async def _shared_allowlist(
    request: Request,
    store: NotificationDeliveryStore,
    owner_id: UUID,
) -> list[str]:
    """Read the shared recipient allowlist without mutating it."""
    notification_items = sorted(await store.list_allowlist(owner_id))
    mail_service = _mail_account_service(request)
    if mail_service is None:
        return notification_items
    try:
        mail_items = sorted(await mail_service.list_allowlist(owner_id))
    except MailUnavailable:
        logger.error("mail_allowlist_unavailable_for_notification_channels")
        return notification_items
    return mail_items or notification_items


async def _sync_in_memory_allowlist(
    request: Request,
    store: NotificationDeliveryStore,
    owner_id: UUID,
) -> None:
    """Mirror the shared allowlist into the in-memory test store only.

    PostgreSQL notification stores read ``mail_recipient_allowlist`` directly,
    so they never need a copy of the allowlist in notification settings.
    """
    if not isinstance(store, InMemoryNotificationStore):
        return
    shared = await _shared_allowlist(request, store, owner_id)
    current = set(await store.list_smtp_allowlist(owner_id))
    missing = [address for address in shared if address not in current]
    if not missing:
        return
    now = datetime.now(UTC)
    for address in missing:
        await store.add_smtp_allowlist(owner_id, address, now)


def install_notification_channels(
    app: FastAPI, authorize: Callable[[Request], Awaitable[UUID]]
) -> None:
    def error_response(request: Request, status: int, code: str, message: str):
        from pda_api.main import Error

        trace_id = getattr(request.state, "trace_id", None) or uuid4()
        body = Error(code=code, message=message, trace_id=trace_id)
        return JSONResponse(body.model_dump(mode="json"), status_code=status)

    @app.exception_handler(NotificationChannelConflict)
    async def channel_conflict(request: Request, _exc: NotificationChannelConflict):
        return error_response(
            request,
            409,
            "notification_channel_conflict",
            translate_server_message(
                "notifications.channel_version_conflict", current_locale(request.app)
            ),
        )

    @app.exception_handler(NotificationChannelNotConfigured)
    async def channel_not_configured(
        request: Request, _exc: NotificationChannelNotConfigured
    ):
        return error_response(
            request,
            409,
            "notification_channel_not_configured",
            translate_server_message(
                "notifications.channel_not_configured", current_locale(request.app)
            ),
        )

    @app.exception_handler(UnsafeDestinationError)
    async def unsafe_destination(request: Request, _exc: UnsafeDestinationError):
        return error_response(
            request,
            422,
            "unsafe_destination",
            translate_server_message(
                "notifications.target_not_allowed", current_locale(request.app)
            ),
        )

    @app.exception_handler(NotificationUnavailable)
    async def channel_storage_unavailable(
        request: Request, exc: NotificationUnavailable
    ):
        exception_class, reason = classify_exception(exc)
        logger.error(
            "notification_storage_unavailable trace_id=%s exception_class=%s "
            "reason=%s traceback=%s",
            getattr(request.state, "trace_id", None),
            exception_class,
            reason,
            sanitize_traceback_text("".join(traceback.format_exception(exc))),
        )
        return error_response(
            request,
            503,
            "storage_unavailable",
            translate_server_message(
                "notifications.storage_unavailable", current_locale(request.app)
            ),
        )

    Owner = Annotated[UUID, Depends(authorize)]

    def require_kind(kind: str) -> ChannelKind:
        if kind not in CHANNEL_KINDS:
            raise HTTPException(422)
        return kind

    def parse_update(
        kind: ChannelKind, payload: dict[str, Any]
    ) -> SmtpChannelUpdate | WebhookChannelUpdate | MqttChannelUpdate:
        model: type[SmtpChannelUpdate | WebhookChannelUpdate | MqttChannelUpdate] = {
            "smtp": SmtpChannelUpdate,
            "webhook": WebhookChannelUpdate,
            "mqtt": MqttChannelUpdate,
        }[kind]
        try:
            return model.model_validate(payload)
        except ValidationError:
            raise HTTPException(422) from None

    @app.get("/api/v1/settings/notifications/channels")
    async def get_notification_channels(
        request: Request, owner_id: Owner
    ) -> NotificationChannelsView:
        store = _resolve_channel_store(request, create=True)
        assert store is not None
        records = {
            record.kind: record for record in await store.list_channels(owner_id)
        }
        routing, version = await store.get_routing_with_version(owner_id)
        allowlist = await _shared_allowlist(request, store, owner_id)
        return NotificationChannelsView(
            channels=ChannelViews(
                smtp=_smtp_view(records.get("smtp")),
                webhook=_webhook_view(records.get("webhook")),
                mqtt=_mqtt_view(records.get("mqtt")),
            ),
            routing=routing,
            routing_version=version,
            allowlist=allowlist,
            allowlist_empty=not allowlist,
        )

    @app.put("/api/v1/settings/notifications/channels/{kind}")
    async def put_notification_channel(
        request: Request,
        kind: str,
        owner_id: Owner,
        body: Annotated[dict[str, Any], Body()],
    ) -> SmtpChannelView | WebhookChannelView | MqttChannelView:
        channel_kind = require_kind(kind)
        parsed = parse_update(channel_kind, body)
        store = _resolve_channel_store(request, create=True)
        assert store is not None
        try:
            existing = await store.get_channel(owner_id, channel_kind)
        except NotificationChannelNotConfigured:
            existing = None
        current_version = existing.version if existing is not None else 0
        if parsed.expected_version != current_version:
            raise NotificationChannelConflict("notification_channel_conflict")
        config = _channel_config_from_update(channel_kind, parsed)
        secret, clear = _secret_payload(parsed)
        secret_present = (
            False
            if clear
            else secret is not None or (existing is not None and existing.has_secret)
        )
        validator = getattr(
            request.app.state, "notification_destination_validator", None
        )
        if not isinstance(validator, SafeDestinationValidator):
            validator = SafeDestinationValidator()
        await _validate_channel_destination(
            validator, channel_kind, config, has_secret=secret_present
        )
        saved = await store.save_channel(
            owner_id,
            channel_kind,
            config,
            datetime.now(UTC),
            secret=secret,
            expected_version=parsed.expected_version,
            clear_secret=clear,
            **_audit_context_kwargs(store.save_channel, request, owner_id),
        )
        return _channel_view(saved, channel_kind)

    @app.get("/api/v1/settings/notifications/routing")
    async def get_notification_routing(
        request: Request, owner_id: Owner
    ) -> NotificationRoutingView:
        store = _resolve_channel_store(request, create=True)
        assert store is not None
        routing, version = await store.get_routing_with_version(owner_id)
        return NotificationRoutingView(routing=routing, version=version)

    @app.put("/api/v1/settings/notifications/routing")
    async def put_notification_routing(
        request: Request, body: NotificationRoutingUpdate, owner_id: Owner
    ) -> NotificationRoutingView:
        store = _resolve_channel_store(request, create=True)
        assert store is not None
        saved, version = await store.set_routing_with_version(
            owner_id,
            body.routing,
            expected_version=body.expected_version,
            now=datetime.now(UTC),
            **_audit_context_kwargs(
                store.set_routing_with_version, request, owner_id
            ),
        )
        return NotificationRoutingView(routing=saved, version=version)

    @app.post("/api/v1/settings/notifications/channels/{kind}/test", status_code=201)
    async def test_notification_channel(
        request: Request,
        kind: str,
        owner_id: Owner,
        body: ChannelTestInput | None = None,
    ) -> ChannelTestResponse:
        channel_kind = require_kind(kind)
        orchestrator = _resolve_orchestrator(request)
        if orchestrator is None:
            raise NotificationUnavailable
        store = orchestrator.store
        if store is None:
            raise NotificationUnavailable
        record = await store.get_channel(owner_id, channel_kind)
        if not record.configured:
            raise NotificationChannelNotConfigured(channel_kind)
        if channel_kind == "smtp":
            await _sync_in_memory_allowlist(request, store, owner_id)
        validator = _resolve_validator(request, orchestrator)
        await _validate_channel_destination(
            validator,
            channel_kind,
            record.config,
            has_secret=record.has_secret,
        )
        severity: Severity = body.severity if body is not None else "NORMAL"
        locale = current_locale(request.app)
        result = await orchestrator.test_channel(
            owner_id,
            channel_kind,
            severity=severity,
            summary=translate_server_message("notifications.test_summary", locale),
            email_subject=translate_server_message(
                "notifications.email_subject", locale, severity=severity
            ),
            trace_id=getattr(request.state, "trace_id", None),
        )
        notification = await orchestrator.service.get(owner_id, result.notification.id)
        sent_count = (
            result.result.recipient_count if result.result.outcome == "sent" else 0
        )
        return ChannelTestResponse(
            notification=notification,
            channel=channel_kind,
            status=result.result.outcome,
            error=result.result.error_code,
            recipient_count=result.result.recipient_count,
            sent_count=sent_count,
        )


__all__ = [
    "ChannelTestInput",
    "ChannelTestResponse",
    "ChannelViews",
    "MqttChannelUpdate",
    "MqttChannelView",
    "NotificationChannelsView",
    "NotificationRoutingUpdate",
    "NotificationRoutingView",
    "SmtpChannelUpdate",
    "SmtpChannelView",
    "WebhookChannelUpdate",
    "WebhookChannelView",
    "install_notification_channels",
]
